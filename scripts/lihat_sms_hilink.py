#!/usr/bin/env python3
"""Lihat SMS masuk dan keluar (terkirim) dari modem Huawei HiLink dan/atau SQLite."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from huawei_lte_api.Client import Client
from huawei_lte_api.Connection import Connection
from huawei_lte_api.enums.sms import BoxTypeEnum, SortTypeEnum
from huawei_lte_api.exceptions import ResponseErrorException

ERROR_HINTS = {
    "100002": "Endpoint SMS tidak didukung/dinonaktifkan oleh firmware modem.",
    "100003": "Tidak punya hak akses (perlu login username & password Web UI).",
    "108006": "Username atau password Web UI salah.",
    "108007": "Terlalu banyak percobaan login gagal; tunggu beberapa menit.",
}


@dataclass
class SmsRecord:
    direction: str      # "IN" atau "OUT"
    origin: str         # "modem:inbox", "modem:sent", "db:archive", "db:sent_log"
    peer: str           # pengirim (IN) atau penerima (OUT)
    timestamp_str: str
    sort_key: float
    status: str
    body: str
    error_msg: str | None = None
    index_id: str | None = None


def load_env_file(env_path: Path) -> None:
    """Baca file .env sederhana tanpa menimpa os.environ yang sudah ada."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


def resolve_credentials(args: argparse.Namespace) -> tuple[str, str, str]:
    script_dir = Path(__file__).resolve().parent
    candidates = [
        Path.cwd() / ".e5770.env",
        script_dir.parent / ".e5770.env",
        Path.home() / "e5770" / ".e5770.env",
        Path.cwd() / ".env",
        script_dir.parent / ".env",
    ]
    for env_file in candidates:
        load_env_file(env_file)

    host = (
        args.host
        or os.getenv("E5770_HOST")
        or "192.168.8.1"
    )
    user = (
        args.user
        or os.getenv("E5770_USER")
        or "admin"
    )
    password = (
        args.password
        or os.getenv("E5770_PASS")
        or ""
    )
    return host, user, password


def normalize_phone(phone: str) -> str:
    p = (phone or "").strip()
    if p.startswith("+62"):
        return "0" + p[3:]
    if p.startswith("62") and len(p) > 6:
        return "0" + p[2:]
    return p


def parse_modem_date(date_str: str) -> tuple[float, str]:
    raw = (date_str or "").strip()
    if not raw:
        return 0.0, "-"
    for fmt in ("%y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return 0.0, raw


def extract_messages(resp: Any) -> list[dict[str, Any]]:
    if not isinstance(resp, dict):
        return []
    messages_node = resp.get("Messages")
    if not isinstance(messages_node, dict):
        return []
    raw = messages_node.get("Message")
    if not raw:
        return []
    return [raw] if isinstance(raw, dict) else list(raw)


def fetch_modem_box(
    client: Client,
    box_type: BoxTypeEnum,
    origin: str,
    direction: str,
    max_items: int,
) -> list[SmsRecord]:
    records: list[SmsRecord] = []
    page = 1
    page_size = min(max(max_items, 1), 50)
    seen_ids: set[str] = set()

    while len(records) < max_items:
        resp = client.sms.get_sms_list(
            page=page,
            box_type=box_type,
            read_count=page_size,
            sort_type=SortTypeEnum.DATE,
            ascending=False,
            unread_preferred=False,
        )
        batch = extract_messages(resp)
        if not batch:
            break

        added = 0
        for msg in batch:
            idx = str(msg.get("Index", ""))
            if idx and idx in seen_ids:
                continue
            if idx:
                seen_ids.add(idx)

            peer = str(msg.get("Phone") or "-")
            date_raw = str(msg.get("Date") or "")
            ts, ts_fmt = parse_modem_date(date_raw)
            body = str(msg.get("Content") or "").strip()

            if direction == "IN":
                smstat = str(msg.get("Smstat", ""))
                status = "UNREAD" if smstat == "0" else ("READ" if smstat == "1" else "INBOX")
            else:
                status = "SENT_MODEM"

            records.append(
                SmsRecord(
                    direction=direction,
                    origin=origin,
                    peer=peer,
                    timestamp_str=ts_fmt,
                    sort_key=ts if ts > 0 else float(idx or 0),
                    status=status,
                    body=body,
                    index_id=idx or None,
                )
            )
            added += 1
            if len(records) >= max_items:
                break

        if len(batch) < page_size or added == 0:
            break
        page += 1

    return records


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def fetch_db_records(db_path: str, direction_filter: str, limit: int) -> list[SmsRecord]:
    p = Path(db_path)
    if not p.is_file():
        print(f"Peringatan: file SQLite tidak ditemukan: {db_path}", file=sys.stderr)
        return []

    records: list[SmsRecord] = []
    uri = f"file:{p.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        if direction_filter in ("all", "in") and table_exists(conn, "sms_archive"):
            rows = conn.execute(
                """
                SELECT id, box, sms_index, sender, sms_date, content, smstat, archived_at
                FROM sms_archive
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            for r in rows:
                ts, ts_fmt = parse_modem_date(str(r["sms_date"] or ""))
                if ts == 0.0 and r["archived_at"]:
                    ts = float(r["archived_at"])
                    ts_fmt = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                smstat = r["smstat"]
                status = "UNREAD" if smstat == 0 else ("READ" if smstat == 1 else "ARCHIVED")
                records.append(
                    SmsRecord(
                        direction="IN",
                        origin="db:archive",
                        peer=str(r["sender"] or "-"),
                        timestamp_str=ts_fmt,
                        sort_key=ts,
                        status=status,
                        body=str(r["content"] or "").strip(),
                        index_id=str(r["sms_index"]),
                    )
                )

        if direction_filter in ("all", "out") and table_exists(conn, "sms_sent_log"):
            rows = conn.execute(
                """
                SELECT id, recipient, message, status, error_msg, sent_at
                FROM sms_sent_log
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            for r in rows:
                sent_at = float(r["sent_at"] or 0)
                ts_fmt = (
                    datetime.fromtimestamp(sent_at).strftime("%Y-%m-%d %H:%M:%S")
                    if sent_at > 0
                    else "-"
                )
                records.append(
                    SmsRecord(
                        direction="OUT",
                        origin="db:sent_log",
                        peer=str(r["recipient"] or "-"),
                        timestamp_str=ts_fmt,
                        sort_key=sent_at,
                        status=str(r["status"] or "SENT"),
                        body=str(r["message"] or "").strip(),
                        error_msg=r["error_msg"],
                        index_id=f"log#{r['id']}",
                    )
                )
    finally:
        conn.close()

    return records


def deduplicate_records(records: list[SmsRecord]) -> list[SmsRecord]:
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[SmsRecord] = []
    for rec in records:
        key = (
            rec.direction,
            normalize_phone(rec.peer),
            rec.timestamp_str,
            " ".join(rec.body.split()),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(rec)
    return unique


def print_threads(records: list[SmsRecord]) -> None:
    grouped: dict[str, list[SmsRecord]] = {}
    for rec in records:
        peer_key = normalize_phone(rec.peer) or "-"
        grouped.setdefault(peer_key, []).append(rec)

    ranked = sorted(
        grouped.items(),
        key=lambda kv: max(item.sort_key for item in kv[1]),
        reverse=True,
    )

    print(f"{'PEER':<18} {'TOTAL':>5} {'IN':>4} {'OUT':>4} {'TERAKHIR':<19}")
    print("-" * 55)
    for peer_key, items in ranked:
        in_cnt = sum(1 for i in items if i.direction == "IN")
        out_cnt = sum(1 for i in items if i.direction == "OUT")
        last_ts = max(items, key=lambda i: i.sort_key).timestamp_str
        print(f"{peer_key:<18} {len(items):>5} {in_cnt:>4} {out_cnt:>4} {last_ts:<19}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Lihat SMS masuk & keluar dari modem HiLink dan/atau database SQLite."
    )
    parser.add_argument(
        "--source",
        choices=["modem", "db", "all"],
        default="all",
        help="Sumber SMS: modem (HiLink API), db (SQLite), atau all (default: all)",
    )
    parser.add_argument(
        "--box",
        choices=["all", "in", "out"],
        default="all",
        help="Filter arah SMS: all, in (masuk), atau out (keluar/terkirim)",
    )
    parser.add_argument(
        "--db",
        default="/mnt/nvme/netmon/modem_sms.db",
        help="Path file SQLite (default: /mnt/nvme/netmon/modem_sms.db)",
    )
    parser.add_argument(
        "-n", "--limit",
        type=int,
        default=30,
        help="Batas jumlah SMS per sumber/folder sebelum digabung (default: 30)",
    )
    parser.add_argument(
        "--peer",
        default="",
        help="Filter nomor pengirim/penerima (mendukung normalisasi 08/62/+62)",
    )
    parser.add_argument(
        "--search",
        default="",
        help="Filter kata kunci pada isi pesan",
    )
    parser.add_argument(
        "--unread",
        action="store_true",
        help="Hanya tampilkan SMS masuk berstatus UNREAD",
    )
    parser.add_argument(
        "--failed-only",
        action="store_true",
        help="Hanya tampilkan SMS keluar yang gagal (FAILED)",
    )
    parser.add_argument(
        "--asc",
        action="store_true",
        help="Urutkan dari terlama ke terbaru (default: terbaru dulu)",
    )
    parser.add_argument(
        "--no-dedup",
        action="store_true",
        help="Jangan dedup saat menggabungkan modem dan SQLite",
    )
    parser.add_argument(
        "--threads",
        action="store_true",
        help="Tampilkan ringkasan thread per nomor",
    )
    parser.add_argument("--host", default=None, help="IP modem Huawei (default: dari env / 192.168.8.1)")
    parser.add_argument("-u", "--user", default=None, help="Username Web UI (default: dari env / admin)")
    parser.add_argument("-p", "--password", default=None, help="Password Web UI (default: dari env)")
    args = parser.parse_args()

    records: list[SmsRecord] = []

    if args.source in ("modem", "all"):
        host, user, password = resolve_credentials(args)
        url = f"http://{user}:{password}@{host}/" if password else f"http://{host}/"
        try:
            with Connection(url, timeout=15) as connection:
                client = Client(connection)
                if args.box in ("all", "in"):
                    records.extend(
                        fetch_modem_box(
                            client,
                            BoxTypeEnum.LOCAL_INBOX,
                            origin="modem:inbox",
                            direction="IN",
                            max_items=args.limit,
                        )
                    )
                if args.box in ("all", "out"):
                    records.extend(
                        fetch_modem_box(
                            client,
                            BoxTypeEnum.LOCAL_SENT,
                            origin="modem:sent",
                            direction="OUT",
                            max_items=args.limit,
                        )
                    )
        except ResponseErrorException as exc:
            err_text = str(exc)
            print(f"HiLink API Error: {err_text}", file=sys.stderr)
            for code, hint in ERROR_HINTS.items():
                if code in err_text:
                    print(f"Diagnosis ({code}): {hint}", file=sys.stderr)
                    break
            if args.source == "modem":
                sys.exit(1)
        except Exception as exc:
            print(f"Peringatan modem tidak dapat diakses: {exc}", file=sys.stderr)
            if args.source == "modem":
                sys.exit(1)

    if args.source in ("db", "all"):
        records.extend(fetch_db_records(args.db, args.box, args.limit))

    if args.unread:
        records = [r for r in records if r.direction == "IN" and r.status == "UNREAD"]

    if args.failed_only:
        records = [r for r in records if r.direction == "OUT" and "FAIL" in r.status.upper()]

    if args.peer:
        target_norm = normalize_phone(args.peer).lower()
        records = [
            r for r in records
            if target_norm in normalize_phone(r.peer).lower()
            or args.peer.lower() in r.peer.lower()
        ]

    if args.search:
        needle = args.search.lower()
        records = [r for r in records if needle in r.body.lower()]

    if args.source == "all" and not args.no_dedup:
        records = deduplicate_records(records)

    records.sort(key=lambda r: r.sort_key, reverse=not args.asc)

    if not records:
        print("Tidak ada SMS yang cocok dengan filter.")
        return

    if args.threads:
        print_threads(records)
        return

    for r in records:
        arrow = "<- IN " if r.direction == "IN" else "-> OUT"
        idx_part = f"#{r.index_id}" if r.index_id else ""
        print(f"[{r.timestamp_str}] {arrow} {r.peer} | {r.status} | {r.origin}{idx_part}")
        if r.error_msg:
            print(f"  Error: {r.error_msg}")
        print(f"  {r.body}\n")


if __name__ == "__main__":
    main()
