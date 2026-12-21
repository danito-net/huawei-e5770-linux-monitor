# Huawei e5770 Monitoring Tools on Linux

Kumpulan script Python dan tools Linux untuk memantau sinyal 4G/LTE, menyimpan telemetri di database SQLite, mengorelasikan kualitas jaringan, serta mengelola SMS pada modem **Huawei E5770**.

## Fitur Utama

- **Monitoring HiLink API (LAN/HTTP):** Membaca nama operator, jumlah bar sinyal, parameter RF (`RSRP`, `RSRQ`, `SINR`, `RSSI`, `cell_id`, `pci`), baterai, trafik, serta *dump* JSON seluruh endpoint read-only.
- **Menyimpan data di SQLite sebanyak 3 Lapisan (WAL):** Memisahkan master perangkat/SIM (`devices`, `sims`), perubahan konfigurasi/state berbasis SHA-256 (`state_changes`), dan time-series 5 menitan (`telemetry`) agar hemat ruang serta ramah eMMC/SD card.
- **Korelasi Lintas Database:** Menggabungkan `modem_hilink.db` dengan `netmon.db` (`eth0`) menggunakan `ATTACH DATABASE` dan pencocokan timestamp terdekat.
- **Tools SMS :** Melalui jalur HiLink API, melihat, mengirim dan menerima SMS.

## Struktur Direktori/Folder

```text
~/e5770/
├── .env.example
├── .gitignore
├── README.md
├── requirements.txt
├── scripts/
│   ├── lihat_sms_hilink.py
│   ├── terima_sms_hilink.py
│   └── kirim_sms_hilink.py
├── sql/
│   └── korelasi.sql
└── systemd/
    ├── modem-collector.service
    └── modem-collector.timer
