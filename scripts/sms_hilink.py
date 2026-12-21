#!/usr/bin/env python3

import argparse
import os
import sys
import time
from pathlib import Path
from huawei_lte_api.Client import Client
from huawei_lte_api.Connection import Connection
from huawei_lte_api.enums.sms import BoxTypeEnum, SortTypeEnum
from huawei_lte_api.exceptions import ResponseErrorException

ERROR_HINTS = {
    "100002": "Endpoint tidak didukung oleh firmware modem.",
    "100003": "Akses ditolak; pastikan username dan password Web UI sudah diisi.",
    "108006": "Username atau password Web UI salah.",
    "108007": "Terlalu banyak percobaan login gagal; tunggu beberapa menit.",
    "113018": "Kapasitas penyimpanan SMS modem penuh; hapus sebagian SMS terlebih dahulu.",
}


def load_env_file(env_path):
    """Baca file .env sederhana tanpa menimpa os.environ yang sudah ada."""
    path = Path(env_path)
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val

def resolve_credentials(args):
    # Cari .env di folder repo/skrip (prioritas .env, lalu .e5770.env)
    script_dir = Path(__file__).resolve().parent
    candidates = [
        Path.cwd() / ".env",
        script_dir.parent / ".env",
        Path.cwd() / ".e5770.env",
        script_dir.parent / ".e5770.env",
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

def extract_messages(resp):
    """Normalisasi hasil xmltodict dari get_sms_list (0, 1, atau banyak SMS)."""
    if not isinstance(resp, dict):
        return []
    messages_node = resp.get("Messages")
    if not isinstance(messages_node, dict):
        return []
    raw = messages_node.get("Message")
    if not raw:
        return []
    return [raw] if isinstance(raw, dict) else list(raw)


def fetch_sms(client, box_type=BoxTypeEnum.LOCAL_INBOX, count=20):
    resp = client.sms.get_sms_list(
        page=1,
        box_type=box_type,
        read_count=count,
        sort_type=SortTypeEnum.DATE,
        ascending=False,
        unread_preferred=False,
    )
    return extract_messages(resp)


def print_message(msg):
    idx = msg.get("Index", "-")
    phone = msg.get("Phone", "-")
    date = msg.get("Date", "-")
    stat = "UNREAD" if str(msg.get("Smstat")) == "0" else "READ"
    content = (msg.get("Content") or "").strip()

    print(f"=== [Index: {idx}] {stat} ===")
    print(f"Dari  : {phone}")
    print(f"Waktu : {date}")
    print(f"Pesan :\n{content}\n")


def cmd_query(client, args):
    # Ambil snapshot Index inbox sebelum mengirim SMS
    before_msgs = fetch_sms(client, BoxTypeEnum.LOCAL_INBOX, count=30)
    known_ids = {str(m.get("Index")) for m in before_msgs if m.get("Index") is not None}

    print(f"Mengirim SMS ke {args.target}: {args.message}")
    send_res = client.sms.send_sms([args.target], args.message)
    if str(send_res) != "OK":
        print(f"Respons pengiriman tidak biasa: {send_res}")

    print(f"Menunggu balasan operator (maks {args.timeout} detik)...")
    deadline = time.time() + args.timeout
    seen_new = {}
    first_reply_at = None

    while time.time() < deadline:
        time.sleep(1.5)
        current_msgs = fetch_sms(client, BoxTypeEnum.LOCAL_INBOX, count=30)

        for msg in current_msgs:
            idx = str(msg.get("Index"))
            if idx in known_ids or idx in seen_new:
                continue

            sender = str(msg.get("Phone") or "")
            if args.from_filter and args.from_filter.lower() not in sender.lower():
                continue

            seen_new[idx] = msg
            if first_reply_at is None:
                first_reply_at = time.time()

        # Tunggu sebentar setelah balasan pertama agar SMS lanjutan/berantai ikut tertangkap
        if first_reply_at is not None and (time.time() - first_reply_at) >= args.settle:
            break

    if not seen_new:
        print("Timeout: Belum ada SMS balasan baru dari operator.")
        sys.exit(1)

    # Tampilkan urut dari yang paling dulu masuk
    replies = sorted(seen_new.values(), key=lambda m: int(m.get("Index", 0)))
    print(f"\nDiterima {len(replies)} SMS balasan:\n")
    for msg in replies:
        print_message(msg)
        idx_int = int(msg["Index"])
        if args.cleanup:
            client.sms.delete_sms(idx_int)
        else:
            try:
                client.sms.set_read(idx_int)
            except Exception:
                pass

    if args.cleanup:
        print(f"{len(replies)} SMS balasan telah dihapus dari inbox (--cleanup).")


def cmd_list(client, args):
    box = BoxTypeEnum.LOCAL_SENT if args.box == "sent" else BoxTypeEnum.LOCAL_INBOX
    messages = fetch_sms(client, box_type=box, count=args.limit)

    if args.unread:
        messages = [m for m in messages if str(m.get("Smstat")) == "0"]

    if not messages:
        print("Tidak ada pesan SMS.")
        return

    for msg in messages:
        print_message(msg)


def cmd_send(client, args):
    res = client.sms.send_sms([args.target], args.message)
    if str(res) == "OK":
        print(f"SMS berhasil dikirim ke {args.target}.")
    else:
        print(f"Status kirim: {res}")


def cmd_delete(client, args):
    if args.all:
        box = BoxTypeEnum.LOCAL_SENT if args.box == "sent" else BoxTypeEnum.LOCAL_INBOX
        messages = fetch_sms(client, box_type=box, count=50)
        if not messages:
            print("Tidak ada SMS untuk dihapus.")
            return
        for msg in messages:
            client.sms.delete_sms(int(msg["Index"]))
        print(f"Berhasil menghapus {len(messages)} SMS dari {args.box}.")
        return

    if args.index is None:
        print("Masukkan nomor Index SMS atau gunakan --all.")
        sys.exit(1)

    client.sms.delete_sms(args.index)
    print(f"Berhasil menghapus SMS pada index {args.index}.")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Kirim dan baca SMS modem Huawei via HiLink API (LAN/HTTP)."
    )
    parser.add_argument(
        "--host",
        default=None,
        help="IP modem Huawei (default: dari .env / E5770_HOST / 192.168.8.1)",
    )
    parser.add_argument(
        "-u", "--user",
        default=None,
        help="Username Web UI (default: dari .env / E5770_USER / admin)",
    )
    parser.add_argument(
        "-p", "--password",
        default=None,
        help="Password Web UI (default: dari .env / E5770_PASS)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. Query shortcode & tunggu balasan otomatis
    p_query = sub.add_parser(
        "query",
        help="Kirim SMS ke shortcode operator lalu tunggu dan tampilkan balasannya.",
    )
    p_query.add_argument("target", help="Shortcode tujuan (misal: 3636)")
    p_query.add_argument("message", help='Isi pesan (misal: "UL INFO")')
    p_query.add_argument(
        "-t", "--timeout",
        type=int,
        default=30,
        help="Waktu tunggu balasan dalam detik (default: 30)",
    )
    p_query.add_argument(
        "--settle",
        type=float,
        default=3.0,
        help="Jeda tambahan setelah balasan pertama untuk menangkap SMS berantai (default: 3.0)",
    )
    p_query.add_argument(
        "--from-filter",
        default="",
        help="Opsional: filter sebagian nama/nomor pengirim (misal: 3636 atau Telkomsel)",
    )
    p_query.add_argument(
        "--cleanup",
        action="store_true",
        help="Hapus otomatis SMS balasan setelah ditampilkan agar inbox tidak penuh",
    )
    p_query.set_defaults(func=cmd_query)

    # 2. Baca daftar SMS
    p_list = sub.add_parser("list", help="Tampilkan daftar SMS di modem.")
    p_list.add_argument(
        "-n", "--limit",
        type=int,
        default=10,
        help="Jumlah SMS yang ditampilkan (default: 10)",
    )
    p_list.add_argument(
        "--unread",
        action="store_true",
        help="Hanya tampilkan SMS yang belum dibaca",
    )
    p_list.add_argument(
        "--box",
        choices=["inbox", "sent"],
        default="inbox",
        help="Folder SMS (default: inbox)",
    )
    p_list.set_defaults(func=cmd_list)

    # 3. Kirim SMS tanpa menunggu balasan
    p_send = sub.add_parser("send", help="Kirim SMS biasa tanpa menunggu balasan.")
    p_send.add_argument("target", help="Nomor atau shortcode tujuan")
    p_send.add_argument("message", help="Isi pesan SMS")
    p_send.set_defaults(func=cmd_send)

    # 4. Hapus SMS
    p_del = sub.add_parser("delete", help="Hapus SMS berdasarkan index atau semua.")
    p_del.add_argument("index", nargs="?", type=int, help="Index SMS yang ingin dihapus")
    p_del.add_argument("--all", action="store_true", help="Hapus semua SMS pada folder terpilih")
    p_del.add_argument(
        "--box",
        choices=["inbox", "sent"],
        default="inbox",
        help="Folder SMS saat memakai --all (default: inbox)",
    )
    p_del.set_defaults(func=cmd_delete)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    host, user, password = resolve_credentials(args)

    if password:
        url = f"http://{user}:{password}@{host}/"
    else:
        url = f"http://{host}/"

    try:
        with Connection(url) as connection:
            client = Client(connection)
            args.func(client, args)
    except ResponseErrorException as exc:
        err_text = str(exc)
        print(f"HiLink API Error: {err_text}")
        for code, hint in ERROR_HINTS.items():
            if code in err_text:
                print(f"Diagnosis ({code}): {hint}")
                break
        sys.exit(1)
    except Exception as exc:
        print(f"Gagal: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
