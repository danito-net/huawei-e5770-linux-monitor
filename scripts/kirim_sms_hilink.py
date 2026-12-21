#!/usr/bin/env python3
"""Kirim SMS via HiLink API Huawei dan simpan log pengirimannya ke SQLite."""

import argparse
import hashlib
import os
import sqlite3
import sys
import time
from pathlib import Path
from huawei_lte_api.Client import Client
from huawei_lte_api.Connection import Connection
from huawei_lte_api.exceptions import ResponseErrorException

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sms_sent_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient     TEXT NOT NULL,
    message       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    status        TEXT NOT NULL,
    api_response  TEXT,
    error_msg     TEXT,
    modem_imei    TEXT,
    sim_iccid     TEXT,
    host          TEXT NOT NULL,
    sent_at       INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sms_sent_recipient
    ON sms_sent_log(recipient);
CREATE INDEX IF NOT EXISTS idx_sms_sent_time
    ON sms_sent_log(sent_at);
"""

ERROR_HINTS = {
    "100002": "Endpoint SMS tidak didukung/dinonaktifkan oleh firmware modem.",
    "100003": "Tidak punya hak akses (perlu login username & password Web UI).",
    "108006": "Username atau password Web UI salah.",
    "108007": "Terlalu banyak percobaan login gagal; tunggu beberapa menit.",
    "113018": "Penyimpanan SMS penuh atau gagal memproses pesan.",
}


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


def resolve_credentials(args) -> tuple[str, str, str]:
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


def init_db(db_path: str) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def compute_hash(recipient: str, message: str, sent_at: int) -> str:
    raw = f"{recipient}|{message}|{sent_at}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def save_sent_log(
    db_path: str,
    *,
    recipient: str,
    message: str,
    status: str,
    api_response: str | None,
    error_msg: str | None,
    modem_imei: str | None,
    sim_iccid: str | None,
    host: str,
    sent_at: int,
) -> None:
    content_hash = compute_hash(recipient, message, sent_at)
    conn = init_db(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO sms_sent_log (
                    recipient, message, content_hash, status,
                    api_response, error_msg, modem_imei, sim_iccid, host, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    recipient,
                    message,
                    content_hash,
                    status,
                    api_response,
                    error_msg,
                    modem_imei,
                    sim_iccid,
                    host,
                    sent_at,
                ),
            )
    finally:
        conn.close()


def read_message(message_arg: str) -> str:
    if message_arg == "-":
        return sys.stdin.read().rstrip("\r\n")
    return message_arg


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Kirim SMS via HiLink API Huawei dan simpan riwayatnya ke SQLite."
    )
    parser.add_argument("target", help="Nomor tujuan atau shortcode (misal: 081234567890 atau 3636)")
    parser.add_argument("message", help='Isi SMS, atau "-" untuk membaca dari stdin')
    parser.add_argument(
        "--db",
        default="/mnt/nvme/netmon/modem_sms.db",
        help="Path file SQLite (default: /mnt/nvme/netmon/modem_sms.db)",
    )
    parser.add_argument("--host", default=None, help="IP modem Huawei (default: dari env / 192.168.8.1)")
    parser.add_argument("-u", "--user", default=None, help="Username Web UI (default: dari env / admin)")
    parser.add_argument("-p", "--password", default=None, help="Password Web UI (default: dari env)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulasi saja: tidak mengirim SMS dan tidak menulis ke SQLite",
    )
    args = parser.parse_args()

    message = read_message(args.message)
    if not message.strip():
        print("Pesan SMS kosong; dibatalkan.", file=sys.stderr)
        sys.exit(1)

    host, user, password = resolve_credentials(args)
    url = f"http://{user}:{password}@{host}/" if password else f"http://{host}/"
    sent_at = int(time.time())

    if args.dry_run:
        print(f"[DRY-RUN] Ke: {args.target} | DB: {args.db} | Host: {host}")
        print(f"[DRY-RUN] Pesan: {message}")
        return

    imei = None
    iccid = None

    try:
        with Connection(url, timeout=20) as connection:
            client = Client(connection)

            try:
                dev_info = client.device.information() or {}
                imei = dev_info.get("Imei")
                iccid = dev_info.get("Iccid")
            except Exception:
                pass

            resp = client.sms.send_sms([args.target], message)
            resp_str = str(resp)
            ok = resp_str == "OK"
            status = "SENT" if ok else "PARTIAL_OR_UNKNOWN"

            save_sent_log(
                args.db,
                recipient=args.target,
                message=message,
                status=status,
                api_response=resp_str,
                error_msg=None if ok else f"Respons tidak biasa: {resp_str}",
                modem_imei=imei,
                sim_iccid=iccid,
                host=host,
                sent_at=sent_at,
            )

            if ok:
                print(f"SMS terkirim ke {args.target} dan tercatat di {args.db}.")
            else:
                print(f"Status kirim tidak biasa ({resp_str}); tercatat di {args.db}.")

    except ResponseErrorException as exc:
        err_text = str(exc)
        save_sent_log(
            args.db,
            recipient=args.target,
            message=message,
            status="FAILED",
            api_response=None,
            error_msg=err_text,
            modem_imei=imei,
            sim_iccid=iccid,
            host=host,
            sent_at=sent_at,
        )
        print(f"HiLink API Error: {err_text}", file=sys.stderr)
        for code, hint in ERROR_HINTS.items():
            if code in err_text:
                print(f"Diagnosis ({code}): {hint}", file=sys.stderr)
                break
        sys.exit(1)

    except Exception as exc:
        err_text = str(exc)
        try:
            save_sent_log(
                args.db,
                recipient=args.target,
                message=message,
                status="FAILED",
                api_response=None,
                error_msg=err_text,
                modem_imei=imei,
                sim_iccid=iccid,
                host=host,
                sent_at=sent_at,
            )
        except Exception:
            pass
        print(f"Gagal mengirim SMS: {err_text}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
