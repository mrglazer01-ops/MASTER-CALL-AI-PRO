import os
import json
import time
import logging
import urllib.request
import urllib.parse
import urllib.error

# =====================================
# MASTER CALL AI PRO
# =====================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

# =====================================
# TOKEN TELEGRAM
# =====================================

TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur!")

TG_API = "https://api.telegram.org/bot" + TOKEN + "/"

GOLD_API = "https://xaus.com/api/v1/spot?compact=1"


# =====================================
# HTTP REQUEST
# =====================================

def get_json(url, timeout=20):

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MasterCallAIPro/1.0"}
    )

    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


# =====================================
# TELEGRAM API
# =====================================

def telegram(method, data=None):

    payload = urllib.parse.urlencode(data or {}).encode()

    req = urllib.request.Request(
        TG_API + method,
        data=payload
    )

    try:
        with urllib.request.urlopen(req, timeout=40) as response:
            result = json.loads(response.read().decode("utf-8"))

    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError("Telegram HTTP {}: {}".format(error.code, detail))

    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram error"))

    return result


# =====================================
# KIRIM PESAN
# =====================================

def kirim(chat_id, pesan):

    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": pesan
    })


# =====================================
# AMBIL HARGA GOLD
# =====================================

def ambil_harga():

    data = get_json(GOLD_API)

    harga = data.get("spot_usd_oz")
    state = data.get("data_state", {})

    if harga is None:
        raise ValueError("Harga GOLD tidak ditemukan")

    if state.get("status") != "fresh":
        raise ValueError("Data GOLD tidak fresh")

    if data.get("stale") is True:
        raise ValueError("Data GOLD sudah lama")

    return {
        "harga": float(harga),
        "status": state.get("status"),
        "waktu": state.get("as_of", "-"),
        "umur": state.get("age_seconds", "-")
    }


# =====================================
# MENU UTAMA
# =====================================

def menu_utama():

    return (
        "MASTER CALL AI PRO\n"
        "========================\n\n"
        "STATUS: ONLINE\n"
        "MARKET: XAUUSD\n"
        "MODE: DEMO\n\n"
        "DAFTAR PERINTAH:\n"
        "/start - Menu utama\n"
        "/status - Status bot\n"
        "/harga - Harga GOLD\n"
        "/analisa - Analisis XAUUSD\n"
        "/help - Bantuan\n\n"
        "AI ANALYSIS: DALAM PENGEMBANGAN"
    )


# =====================================
# STATUS BOT
# =====================================

def pesan_status():

    try:
        data = ambil_harga()

        return (
            "MASTER CALL AI PRO\n"
            "========================\n"
            "BOT: ONLINE\n"
            "TELEGRAM: CONNECTED\n"
            "GOLD API: CONNECTED\n"
            "DATA: {}\n"
            "HARGA: ${:,.2f}\n"
            "AI ANALYSIS: BELUM AKTIF"
        ).format(
            data["status"].upper(),
            data["harga"]
        )

    except Exception as error:

        logging.exception("Status error")

        return (
            "MASTER CALL AI PRO\n"
            "BOT: ONLINE\n"
            "GOLD API: ERROR\n"
            "ERROR: {}"
        ).format(type(error).__name__)


# =====================================
# HARGA GOLD
# =====================================

def pesan_harga():

    data = ambil_harga()

    return (
        "MASTER CALL AI PRO\n"
        "========================\n"
        "MARKET: XAUUSD\n"
        "SOURCE: XAUS API\n\n"
        "HARGA GOLD: ${:,.2f}\n"
        "STATUS: {}\n"
        "UMUR DATA: {} detik\n"
        "WAKTU: {}\n\n"
        "CATATAN:\n"
        "Harga ini referensi spot GOLD.\n"
        "Bukan harga Bid/Ask broker MT5."
    ).format(
        data["harga"],
        data["status"].upper(),
        data["umur"],
        data["waktu"]
    )


# =====================================
# ANALISIS XAUUSD
# =====================================

def pesan_analisa():

    try:
        data = ambil_harga()

        return (
            "MASTER CALL AI PRO\n"
            "========================\n"
            "MARKET: XAUUSD\n"
            "HARGA SPOT: ${:,.2f}\n"
            "DATA: {}\n\n"
            "ANALYSIS STATUS:\n"
            "CANDLE M1-H4: BELUM TERHUBUNG\n"
            "ICT/SMC: BELUM DIAKTIFKAN\n"
            "FUNDAMENTAL: BELUM DIAKTIFKAN\n\n"
            "SIGNAL: NO TRADE\n"
            "ALASAN: Data candlestick belum tersedia."
        ).format(
            data["harga"],
            data["status"].upper()
        )

    except Exception as error:

        logging.exception("Analysis error")

        return (
            "ANALISIS BELUM TERSEDIA\n"
            "ERROR: {}"
        ).format(type(error).__name__)


# =====================================
# PROSES PESAN TELEGRAM
# =====================================

def proses_pesan(message):

    chat_id = message["chat"]["id"]

    teks = message.get("text", "").strip().lower()

    logging.info("Pesan masuk: %s", teks)

    if teks in ["/start", "/help"]:

        kirim(chat_id, menu_utama())

    elif teks == "/status":

        kirim(chat_id, pesan_status())

    elif teks == "/harga":

        try:
            kirim(chat_id, pesan_harga())

        except Exception as error:

            logging.exception("Price error")

            kirim(
                chat_id,
                "GAGAL MENGAMBIL HARGA GOLD.\n"
                "ERROR: {}".format(type(error).__name__)
            )

    elif teks == "/analisa":

        kirim(chat_id, pesan_analisa())

    else:

        kirim(
            chat_id,
            "Perintah tidak dikenal.\n"
            "Ketik /start untuk melihat menu."
        )


# =====================================
# MAIN POLLING
# =====================================

def main():

    logging.info("MASTER CALL AI PRO STARTING")

    bot = telegram("getMe")

    username = bot["result"]["username"]

    logging.info("BOT CONNECTED: @%s", username)

    telegram("deleteWebhook", {
        "drop_pending_updates": "false"
    })

    offset = None

    logging.info("TELEGRAM POLLING ACTIVE")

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

                    except Exception:
                        logging.exception("Message error")

        except Exception:

            logging.exception("Polling error")

            time.sleep(5)


# =====================================
# START BOT
# =====================================

if __name__ == "__main__":
    main()
