#!/usr/bin/env python3
"""Arsipkan SMS masuk dari modem Huawei (HiLink API) ke database SQLite."""

import argparse
import hashlib
import os
import sqlite3
import sys
import time
from pathlib import Path
from huawei_lte_api.Client import Client
from huawei_lte_api.Connection import Connection
from huawei_lte_api.enums.sms import BoxTypeEnum, SortTypeEnum
from huawei_lte_api.exceptions import ResponseErrorException

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sms_archive (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    box           TEXT NOT NULL,
    sms_index     INTEGER NOT NULL,
    sender        TEXT NOT NULL,
    sms_date      TEXT NOT NULL,
    content       TEXT NOT NULL,
    smstat        INTEGER,
    msg_type      INTEGER,
    content_hash  TEXT NOT NULL,
    modem_imei    TEXT,
    sim_iccid     TEXT,
    archived_at   INTEGER NOT NULL,
    UNIQUE(box, sms_index, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_sms_archive_date
    ON sms_archive(sms_date);
CREATE INDEX IF NOT EXISTS idx_sms_archive_sender
    ON sms_archive(sender);
"""

def load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k and k not in os.environ:
            os.environ[k] = v

def extract_messages(resp):
    """Normalisasi hasil get_sms_list (0, 1, atau banyak SMS)."""
    if not isinstance(resp, dict):
        return []
    messages_node = resp.get("Messages")
    if not isinstance(messages_node, dict):
        return []
    raw = messages_node.get("Message")
    if not raw:
        return []
    return [raw] if isinstance(raw, dict) else list(raw)


def init_db(db_path):
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def compute_hash(box, sms_index, sender, sms_date, content):
    raw = f"{box}|{sms_index}|{sender}|{sms_date}|{content}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fetch_all_inbox(client, page_size=50):
    """Ambil seluruh SMS masuk lintas halaman."""
    all_msgs = []
    page = 1
    seen_indices = set()

    while True:
        resp = client.sms.get_sms_list(
            page=page,
            box_type=BoxTypeEnum.LOCAL_INBOX,
            read_count=page_size,
            sort_type=SortTypeEnum.DATE,
            ascending=True,
            unread_preferred=False,
        )
        batch = extract_messages(resp)
        if not batch:
            break

        new_in_page = 0
        for msg in batch:
            idx = str(msg.get("Index", ""))
            if idx and idx not in seen_indices:
                seen_indices.add(idx)
                all_msgs.append(msg)
                new_in_page += 1

        if len(batch) < page_size or new_in_page == 0:
            break
        page += 1

    return all_msgs


def main():

    repo_root = Path(__file__).resolve().parent.parent

    for env_path in (Path.cwd() / ".e5770.env", repo_root / ".e5770.env", repo_root / ".env"):
        load_env_file(env_path)

    parser = argparse.ArgumentParser(
        description="Pindahkan/arsipkan semua SMS masuk modem Huawei ke SQLite."
    )

    parser.add_argument(
        "--db",
        default="/mnt/nvme/netmon/modem_sms.db",
        help="Path file SQLite tujuan (default: /mnt/nvme/netmon/modem_sms.db)",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("HUAWEI_HOST") or os.getenv("E5770_HOST", "192.168.8.1"),
        help="IP modem Huawei (default: 192.168.8.1)",
    )
    parser.add_argument(
        "-u", "--user",
        default=os.getenv("HUAWEI_USER") or os.getenv("E5770_USER", "admin"),
        help="Username Web UI (default: admin)",
    )
    parser.add_argument(
        "-p", "--password",
        default=os.getenv("HUAWEI_PASS") or os.getenv("E5770_PASS", ""),
        help="Password Web UI",
    )
    parser.add_argument(
        "--delete-after-archive",
        action="store_true",
        help="Hapus SMS dari inbox modem setelah berhasil masuk ke SQLite",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulasi saja: tidak menulis ke SQLite dan tidak menghapus SMS di modem",
    )
    args = parser.parse_args()

    url = (
        f"http://{args.user}:{args.password}@{args.host}/"
        if args.password
        else f"http://{args.host}/"
    )

    now_ts = int(time.time())
    inserted = 0
    duplicates = 0
    deleted = 0

    try:
        with Connection(url, timeout=15) as connection:
            client = Client(connection)

            dev_info = {}
            try:
                dev_info = client.device.information() or {}
            except Exception:
                pass

            imei = dev_info.get("Imei")
            iccid = dev_info.get("Iccid")

            messages = fetch_all_inbox(client)
            if not messages:
                print("Tidak ada SMS masuk di inbox modem.")
                return

            if args.dry_run:
                print(f"[DRY-RUN] Ditemukan {len(messages)} SMS masuk.")
                for m in messages:
                    print(
                        f"  - Index {m.get('Index')} | {m.get('Date')} | "
                        f"{m.get('Phone')} | {(m.get('Content') or '').splitlines()[0] if m.get('Content') else ''}"
                    )
                return

            conn = init_db(args.db)
            try:
                with conn:
                    for msg in messages:
                        sms_index = int(msg["Index"])
                        sender = str(msg.get("Phone") or "")
                        sms_date = str(msg.get("Date") or "")
                        content = str(msg.get("Content") or "")
                        smstat = int(msg["Smstat"]) if str(msg.get("Smstat", "")).isdigit() else None
                        msg_type = int(msg["SmsType"]) if str(msg.get("SmsType", "")).isdigit() else None
                        content_hash = compute_hash("inbox", sms_index, sender, sms_date, content)

                        cur = conn.execute(
                            """
                            INSERT OR IGNORE INTO sms_archive (
                                box, sms_index, sender, sms_date, content,
                                smstat, msg_type, content_hash, modem_imei, sim_iccid, archived_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                "inbox", sms_index, sender, sms_date, content,
                                smstat, msg_type, content_hash, imei, iccid, now_ts,
                            ),
                        )

                        if cur.rowcount == 1:
                            inserted += 1
                            archived_ok = True
                        else:
                            duplicates += 1
                            archived_ok = True

                        if args.delete_after_archive and archived_ok:
                            client.sms.delete_sms(sms_index)
                            deleted += 1
            finally:
                conn.close()

    except ResponseErrorException as exc:
        print(f"HiLink API Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Gagal: {exc}", file=sys.stderr)
        sys.exit(1)

    print(
        f"Selesai. Baru tersimpan: {inserted}, Duplikat (dilewati): {duplicates}, "
        f"Dihapus dari modem: {deleted}"
    )


if __name__ == "__main__":
    main()
