import os
import json
import time
import urllib.request
import urllib.parse

# =================================
# MASTER CALL AI PRO
# =================================

TOKEN = (
    os.getenv("9170799519:AAHLRWfWJnA7aEQBilmsc2kQ0JOG86pCF7M")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur!")

TG_API = f"https://api.telegram.org/bot{TOKEN}/"
GOLD_API = "https://xaus.com/api/v1/spot?compact=1"

# =================================
# HTTP REQUEST
# =================================

def get_json(url, timeout=20):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MasterCallAIPro/1.0"}
    )

    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode())


def telegram(method, data=None):
    payload = urllib.parse.urlencode(data or {}).encode()

    req = urllib.request.Request(
        TG_API + method,
        data=payload
    )

    with urllib.request.urlopen(req, timeout=40) as response:
        return json.loads(response.read().decode())


def kirim(chat_id, pesan):
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": pesan
    })


# =================================
# GOLD PRICE
# =================================

def ambil_harga():
    data = get_json(GOLD_API)

    harga = data.get("spot_usd_oz")
    state = data.get("data_state", {})
    status = state.get("status", "unknown")

    if harga is None:
        raise ValueError("Harga GOLD tidak tersedia")

    if status != "fresh" or data.get("stale") is True:
        raise ValueError("Data harga GOLD sudah stale")

    return {
        "harga": float(harga),
        "status": status,
        "waktu": state.get("as_of", "-"),
        "umur": state.get("age_seconds", "-")
    }


# =================================
# FORMAT HARGA
# =================================

def pesan_harga():
    data = ambil_harga()

    return (
        "🔥 MASTER CALL AI PRO\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "MARKET: XAUUSD\n"
        "SOURCE: XAUS GOLD API\n\n"
        f"HARGA GOLD: ${data['harga']:,.2f}\n"
        f"STATUS DATA: {data['status'].upper()}\n"
        f"UMUR DATA: {data['umur']} detik\n"
        f"WAKTU QUOTE: {data['waktu']}\n\n"
        "DATA: LIVE SPOT REFERENCE\n"
        "Bukan harga Bid/Ask broker MT5."
    )


# =================================
# TELEGRAM COMMAND
# =================================

def proses_pesan(message):

    chat_id = message["chat"]["id"]
    teks = message.get("text", "").strip().lower()

    if teks == "/start" or teks == "/help":

        kirim(
            chat_id,
            "🔥 MASTER CALL AI PRO\n"
            "ADVANCED XAUUSD SYSTEM\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "STATUS: ONLINE\n"
            "MARKET: XAUUSD\n"
            "MODE: DEMO\n\n"
            "DAFTAR PERINTAH:\n"
            "/start - Menu utama\n"
            "/help - Bantuan\n"
            "/status - Status sistem\n"
            "/harga - Harga GOLD terbaru\n"
            "/analisa - Status analisis\n\n"
            "AI ANALYSIS: DALAM PENGEMBANGAN"
        )

    elif teks == "/status":

        try:
            data = ambil_harga()

            pesan = (
                "🔥 MASTER CALL AI PRO\n"
                "BOT: ONLINE\n"
                "TELEGRAM: CONNECTED\n"
                "GOLD API: CONNECTED\n"
                f"DATA: {data['status'].upper()}\n"
                f"HARGA: ${data['harga']:,.2f}\n"
                "AI ANALYSIS: BELUM AKTIF"
            )

        except Exception as error:
            pesan = (
                "MASTER CALL AI PRO\n"
                "BOT: ONLINE\n"
                "GOLD API: ERROR\n"
                f"ERROR: {type(error).__name__}"
            )

        kirim(chat_id, pesan)

    elif teks == "/harga":

        try:
            kirim(chat_id, pesan_harga())

        except Exception as error:
            kirim(
                chat_id,
                "Gagal mengambil harga GOLD.\n"
                f"Error: {type(error).__name__}"
            )

    elif teks == "/analisa":

        try:
            data = ambil_harga()

            kirim(
                chat_id,
                "🔥 MASTER CALL AI PRO\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "MARKET: XAUUSD\n"
                f"HARGA SPOT: ${data['harga']:,.2f}\n"
                f"DATA: {data['status'].upper()}\n\n"
                "AI ANALYSIS: BELUM AKTIF\n"
                "CANDLE M1-H4: BELUM TERHUBUNG\n"
                "ICT/SMC: BELUM DIAKTIFKAN\n\n"
                "SIGNAL: NO TRADE\n"
                "Alasan: Data candlestick dan "
                "konfirmasi strategi belum tersedia."
            )

        except Exception as error:
            kirim(
                chat_id,
                "ANALISIS BELUM TERSEDIA.\n"
                f"Error: {type(error).__name__}"
            )

    else:

        kirim(
            chat_id,
            "Perintah tidak dikenal.\n"
            "Ketik /start untuk melihat menu."
        )


# =================================
# START BOT
# =================================

print("MASTER CALL AI PRO STARTING...")

telegram("deleteWebhook", {
    "drop_pending_updates": "true"
})

offset = None

print("TELEGRAM POLLING ACTIVE")

while True:

    try:
        params = {"timeout": 25}

        if offset is not None:
            params["offset"] = offset

        result = telegram("getUpdates", params)

        for update in result.get("result", []):

            offset = update["update_id"] + 1

            if "message" in update:
                try:
                    proses_pesan(update["message"])

                except Exception as error:
                    print(
                        "Message error:",
                        type(error).__name__
                    )

    except Exception as error:

        print(
            "Connection error:",
            type(error).__name__
        )

        time.sleep(5)
