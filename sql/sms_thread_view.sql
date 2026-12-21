-- Normalisasi nomor HP Indonesia agar 08xxx, 628xxx, dan +628xxx masuk ke thread yang sama.

DROP VIEW IF EXISTS sms_thread;

CREATE VIEW sms_thread AS
WITH normalized_events AS (
    -- 1. SMS Masuk (dari sms_archive)
    SELECT
        'IN' AS direction,
        'inbox' AS source_table,
        a.id AS source_id,
        a.sender AS raw_peer,
        CASE
            WHEN trim(a.sender) LIKE '+62%' THEN '0' || substr(trim(a.sender), 4)
            WHEN trim(a.sender) LIKE '62%'  THEN '0' || substr(trim(a.sender), 3)
            ELSE trim(a.sender)
        END AS peer_number,
        a.content AS message,
        CASE
            WHEN a.smstat = 0 THEN 'UNREAD'
            WHEN a.smstat = 1 THEN 'READ'
            ELSE 'INBOX'
        END AS status,
        NULL AS error_msg,
        NULL AS host,
        a.modem_imei AS modem_imei,
        a.sim_iccid AS sim_iccid,
        CASE
            WHEN a.sms_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9] *' THEN
                CAST(strftime('%s',
                    '20' || substr(a.sms_date, 1, 2) || '-' ||
                    substr(a.sms_date, 4, 2) || '-' ||
                    substr(a.sms_date, 7, 2) || ' ' ||
                    substr(a.sms_date, 10)
                ) AS INTEGER)
            WHEN a.sms_date GLOB '[0-9][0-9][0-9][0-9]-*' THEN
                CAST(strftime('%s', a.sms_date) AS INTEGER)
            ELSE a.archived_at
        END AS event_ts,
        a.sms_date AS raw_time
    FROM sms_archive a

    UNION ALL

    -- 2. SMS Keluar (dari sms_sent_log)
    SELECT
        'OUT' AS direction,
        'sent_log' AS source_table,
        s.id AS source_id,
        s.recipient AS raw_peer,
        CASE
            WHEN trim(s.recipient) LIKE '+62%' THEN '0' || substr(trim(s.recipient), 4)
            WHEN trim(s.recipient) LIKE '62%'  THEN '0' || substr(trim(s.recipient), 3)
            ELSE trim(s.recipient)
        END AS peer_number,
        s.message AS message,
        s.status AS status,
        s.error_msg AS error_msg,
        s.host AS host,
        s.modem_imei AS modem_imei,
        s.sim_iccid AS sim_iccid,
        s.sent_at AS event_ts,
        datetime(s.sent_at, 'unixepoch', 'localtime') AS raw_time
    FROM sms_sent_log s
)
SELECT
    peer_number,
    direction,
    status,
    datetime(event_ts, 'unixepoch', 'localtime') AS waktu,
    event_ts,
    raw_peer,
    message,
    error_msg,
    host,
    source_table,
    source_id,
    modem_imei,
    sim_iccid
FROM normalized_events;
