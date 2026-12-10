import os
import json
import time
import urllib.request
import urllib.parse
import urllib.error
import logging

# ==========================================
# MASTER CALL AI PRO
# XAUUSD TELEGRAM BOT
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

# ==========================================
# CONFIGURATION
# ==========================================

TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)

if not TOKEN:
    raise RuntimeError(
        "BOT_TOKEN belum diatur di Environment Variables!"
    )

TG_API = f"https://api.telegram.org/bot{TOKEN}/"

GOLD_API = "https://xaus.com/api/v1/spot?compact=1"


# ==========================================
# HTTP REQUEST
# ==========================================

def get_json(url, timeout=20):

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "MasterCallAIPro/1.0"
        }
    )

    with urllib.request.urlopen(
        req,
        timeout=timeout
    ) as response:

        return json.loads(
            response.read().decode("utf-8")
        )


# ==========================================
# TELEGRAM API
# ==========================================

def telegram(method, data=None):

    payload = urllib.parse.urlencode(
        data or {}
    ).encode()

    req = urllib.request.Request(
        TG_API + method,
        data=payload
    )

    try:
        with urllib.request.urlopen(
            req,
            timeout=40
        ) as response:

            result = json.loads(
                response.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:

        detail = error.read().decode(
            "utf-8",
            errors="replace"
        )

        raise RuntimeError(
            f"Telegram HTTP {error.code}: {detail}"
        )

    if not result.get("ok"):
        raise RuntimeError(
            result.get("description", "Telegram API error")
        )

    return result


# ==========================================
# SEND MESSAGE
# ==========================================

def kirim(chat_id, pesan):

    telegram(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": pesan
        }
    )


# ==========================================
# GOLD PRICE
# ==========================================

def ambil_harga():

    data = get_json(GOLD_API)

    harga = data.get("spot_usd_oz")

    state = data.get("data_state", {})

    status = state.get(
        "status",
        "unknown"
    )

    if harga is None:
        raise ValueError(
            "Harga GOLD tidak tersedia"
        )

    if status != "fresh" or data.get("stale") is True:
        raise ValueError(
            "Data GOLD sudah tidak fresh"
        )

    return {
        "harga": float(harga),
        "status": status,
        "waktu": state.get("as_of", "-"),
        "umur": state.get("age_seconds", "-")
    }


# ==========================================
# START MENU
# ==========================================

def menu_utama():

    return (
        "🔥 MASTER CALL AI PRO\n"
        "ADVANCED XAUUSD SYSTEM\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "STATUS: ONLINE\n"
        "MARKET: XAUUSD\n"
        "MODE: DEMO\n\n"
        "DAFTAR PERINTAH:\n\n"
        "/start - Menu utama\n"
        "/help - Bantuan\n"
        "/status - Status sistem\n"
        "/harga - Harga GOLD terbaru\n"
        "/analisa - Analisis XAUUSD\n\n"
        "AI ANALYSIS: DALAM PENGEMBANGAN"
    )


# ==========================================
# STATUS SYSTEM
# ==========================================

def pesan_status():

    try:

        data = ambil_harga()

        return (
            "🔥 MASTER CALL AI PRO\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "BOT: ONLINE\n"
            "TELEGRAM: CONNECTED\n"
            "GOLD API: CONNECTED\n"
            f"DATA: {data['status'].upper()}\n"
            f"HARGA: ${data['harga']:,.2f}\n\n"
            "AI ANALYSIS: BELUM AKTIF"
        )

    except Exception as error:

        logging.exception("Status error")

        return (
            "MASTER CALL AI PRO\n"
            "BOT: ONLINE\n"
            "GOLD API: ERROR\n"
            f"ERROR: {type(error).__name__}"
        )


# ==========================================
# GOLD PRICE MESSAGE
# ==========================================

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
        f"WAKTU: {data['waktu']}\n\n"
        "CATATAN:\n"
        "Ini harga referensi spot GOLD.\n"
        "Bukan harga Bid/Ask broker MT5."
    )


# ==========================================
# XAUUSD ANALYSIS
# ==========================================

def pesan_analisa():

    try:

        data = ambil_harga()

        return (
            "🔥 MASTER CALL AI PRO\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "MARKET: XAUUSD\n"
            f"HARGA SPOT: ${data['harga']:,.2f}\n"
            f"DATA: {data['status'].upper()}\n\n"
            "ANALYSIS STATUS:\n"
            "CANDLE M1-H4: BELUM TERHUBUNG\n"
            "ICT/SMC: BELUM DIAKTIFKAN\n"
            "FUNDAMENTAL: BELUM DIAKTIFKAN\n\n"
            "SIGNAL: NO TRADE\n\n"
            "ALASAN:\n"
            "Data candlestick dan konfirmasi "
            "strategi belum tersedia."
        )

    except Exception as error:

        logging.exception("Analysis error")

        return (
            "ANALISIS BELUM TERSEDIA\n"
            f"ERROR: {type(error).__name__}"
        )


# ==========================================
# PROCESS TELEGRAM MESSAGE
# ==========================================

def proses_pesan(message):

    chat_id = message["chat"]["id"]

    teks = message.get(
        "text",
        ""
    ).strip().lower()

    logging.info(
        "Pesan diterima: %s",
        teks
    )

    if teks in ["/start", "/help"]:

        kirim(
            chat_id,
            menu_utama()
        )

    elif teks == "/status":

        kirim(
            chat_id,
            pesan_status()
        )

    elif teks == "/harga":

        try:

            kirim(
                chat_id,
                pesan_harga()
            )

        except Exception as error:

            logging.exception("Price error")

            kirim(
                chat_id,
                "GAGAL MENGAMBIL HARGA GOLD.\n"
                f"ERROR: {type(error).__name__}"
            )

    elif teks == "/analisa":

        kirim(
            chat_id,
            pesan_analisa()
        )

    else:

        kirim(
            chat_id,
            "Perintah tidak dikenal.\n\n"
            "Ketik /start untuk melihat menu."
        )


# ==========================================
# MAIN POLLING
# ==========================================

def main():

    logging.info(
        "MASTER CALL AI PRO STARTING..."
    )

    # Pastikan token valid dan bot dapat diakses.
    bot_info = telegram("getMe")

    logging.info(
        "BOT CONNECTED: @%s",
        bot_info["result"]["username"]
    )

    # Aktifkan polling, hapus webhook lama.
    telegram(
        "deleteWebhook",
        {
            "drop_pending_updates": "false"
        }
    )

    offset = None

    logging.info(
        "TELEGRAM POLLING ACTIVE"
    )

    while True:

        try:

            params = {
                "timeout": 25
            }

            if offset is not None:
                params["offset"] = offset

            result = telegram(
                "getUpdates",
                params
            )

            for update in result.get("result", []):

                offset = update["update_id"] + 1

                if "message" in update:

                    try:

                        proses_pesan(
                            update["message"]
                        )

                    except Exception:

                        logging.exception(
                            "Message processing error"
                        )

        except Exception:

            logging.exception(
                "Polling connection error"
            )

            time.sleep(5)


# ==========================================
# RUN APPLICATION
# ==========================================

if __name__ == "__main__":
    main()
