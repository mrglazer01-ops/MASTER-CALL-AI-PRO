import os
import json
import time
import logging
import urllib.request
import urllib.parse
import urllib.error

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

# =====================================
# CONFIGURATION
# =====================================

TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)

TWELVE_API_KEY = os.getenv("TWELVE_DATA_API_KEY")

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur!")

TG_API = "https://api.telegram.org/bot" + TOKEN + "/"
GOLD_API = "https://xaus.com/api/v1/spot?compact=1"
TWELVE_API = "https://api.twelvedata.com/time_series"

TIMEFRAMES = {
    "M1": "1min",
    "M5": "5min",
    "M15": "15min",
    "H1": "1h",
    "H4": "4h"
}

# =====================================
# HTTP REQUEST
# =====================================

def get_json(url, timeout=25):

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MasterCallAIPro/2.0"}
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
        raise RuntimeError(
            "Telegram HTTP {}: {}".format(error.code, detail)
        )

    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram error"))

    return result


def kirim(chat_id, pesan):

    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": pesan
    })


# =====================================
# GOLD PRICE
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
# TWELVE DATA CANDLES
# =====================================

def ambil_candle(interval="M5", jumlah=50):

    if not TWELVE_API_KEY:
        raise RuntimeError("TWELVE_DATA_API_KEY belum dipasang")

    if interval not in TIMEFRAMES:
        raise ValueError("Timeframe tidak valid")

    params = {
        "symbol": "XAU/USD",
        "interval": TIMEFRAMES[interval],
        "outputsize": jumlah,
        "apikey": TWELVE_API_KEY,
        "format": "JSON"
    }

    url = TWELVE_API + "?" + urllib.parse.urlencode(params)

    data = get_json(url)

    if data.get("status") == "error":
        raise RuntimeError(data.get("message", "Twelve Data error"))

    candles = data.get("values")

    if not candles:
        raise RuntimeError("Data candle tidak tersedia")

    candles.reverse()

    return candles


# =====================================
# BASIC TECHNICAL ANALYSIS
# =====================================

def analisa_tren():

    candles = ambil_candle("M5", 50)

    closes = [
        float(candle["close"])
        for candle in candles
    ]

    if len(closes) < 21:
        raise RuntimeError("Candle belum cukup")

    harga = closes[-1]

    sma9 = sum(closes[-9:]) / 9
    sma21 = sum(closes[-21:]) / 21

    if sma9 > sma21 and harga > sma9:
        tren = "BULLISH"

    elif sma9 < sma21 and harga < sma9:
        tren = "BEARISH"

    else:
        tren = "SIDEWAYS"

    support = min(
        float(c["low"]) for c in candles[-20:]
    )

    resistance = max(
        float(c["high"]) for c in candles[-20:]
    )

    return {
        "harga": harga,
        "sma9": sma9,
        "sma21": sma21,
        "tren": tren,
        "support": support,
        "resistance": resistance
    }


# =====================================
# MAIN MENU
# =====================================

def menu_utama():

    return (
        "MASTER CALL AI PRO V2\n"
        "========================\n\n"
        "STATUS: ONLINE\n"
        "MARKET: XAUUSD\n"
        "MODE: DEMO\n\n"
        "PERINTAH:\n"
        "/start - Menu utama\n"
        "/status - Status bot\n"
        "/harga - Harga GOLD\n"
        "/candle - Candle M5\n"
        "/candle M1 - Candle M1\n"
        "/candle M5 - Candle M5\n"
        "/candle M15 - Candle M15\n"
        "/candle H1 - Candle H1\n"
        "/candle H4 - Candle H4\n"
        "/analisa - Analisis XAUUSD\n"
        "/help - Bantuan\n\n"
        "AI ANALYSIS: DEVELOPMENT"
    )


# =====================================
# STATUS
# =====================================

def pesan_status():

    try:
        data = ambil_harga()

        return (
            "MASTER CALL AI PRO V2\n"
            "BOT: ONLINE\n"
            "TELEGRAM: CONNECTED\n"
            "GOLD API: CONNECTED\n"
            "DATA: {}\n"
            "HARGA: ${:,.2f}\n"
            "TWELVE DATA: {}\n"
            "ANALYSIS: BASIC"
        ).format(
            data["status"].upper(),
            data["harga"],
            "KEY TERPASANG" if TWELVE_API_KEY else "BELUM DIPASANG"
        )

    except Exception as error:

        logging.exception("Status error")

        return "STATUS ERROR: {}".format(str(error)[:200])


# =====================================
# GOLD PRICE MESSAGE
# =====================================

def pesan_harga():

    data = ambil_harga()

    return (
        "MASTER CALL AI PRO\n"
        "MARKET: XAUUSD\n"
        "SOURCE: XAUS API\n\n"
        "HARGA GOLD: ${:,.2f}\n"
        "STATUS: {}\n"
        "UMUR DATA: {} detik\n"
        "WAKTU: {}\n\n"
        "CATATAN:\n"
        "Harga referensi spot GOLD.\n"
        "Bukan Bid/Ask broker MT5."
    ).format(
        data["harga"],
        data["status"].upper(),
        data["umur"],
        data["waktu"]
    )


# =====================================
# CANDLE MESSAGE
# =====================================

def pesan_candle(interval="M5"):

    candles = ambil_candle(interval, 5)

    pesan = (
        "MASTER CALL AI PRO\n"
        "CANDLE XAU/USD {}\n"
        "========================\n"
    ).format(interval)

    for candle in candles[-5:]:

        pesan += (
            "\nWaktu: {}\n"
            "Open: {}\n"
            "High: {}\n"
            "Low: {}\n"
            "Close: {}\n"
        ).format(
            candle.get("datetime", "-"),
            candle.get("open", "-"),
            candle.get("high", "-"),
            candle.get("low", "-"),
            candle.get("close", "-")
        )

    return pesan


# =====================================
# ANALYSIS MESSAGE
# =====================================

def pesan_analisa():

    try:

        data = analisa_tren()

        return (
            "MASTER CALL AI PRO V2\n"
            "========================\n"
            "MARKET: XAUUSD\n"
            "TIMEFRAME: M5\n\n"
            "HARGA CANDLE: {:.2f}\n"
            "SMA 9: {:.2f}\n"
            "SMA 21: {:.2f}\n\n"
            "TREND: {}\n"
            "SUPPORT: {:.2f}\n"
            "RESISTANCE: {:.2f}\n\n"
            "ICT/SMC: BELUM DIAKTIFKAN\n"
            "FUNDAMENTAL: BELUM DIAKTIFKAN\n\n"
            "SIGNAL: NO TRADE\n"
            "ALASAN: Sistem konfirmasi entry belum lengkap."
        ).format(
            data["harga"],
            data["sma9"],
            data["sma21"],
            data["tren"],
            data["support"],
            data["resistance"]
        )

    except Exception as error:

        logging.exception("Analysis error")

        return (
            "ANALISIS BELUM TERSEDIA\n"
            "ERROR: {}"
        ).format(str(error)[:250])


# =====================================
# MESSAGE HANDLER
# =====================================

def proses_pesan(message):

    chat_id = message["chat"]["id"]

    teks = message.get("text", "").strip()

    perintah = teks.lower()

    logging.info("Pesan masuk: %s", teks)

    if perintah in ["/start", "/help"]:

        kirim(chat_id, menu_utama())

    elif perintah == "/status":

        kirim(chat_id, pesan_status())

    elif perintah == "/harga":

        try:
            kirim(chat_id, pesan_harga())

        except Exception as error:
            logging.exception("Price error")
            kirim(chat_id, "HARGA ERROR: " + str(error)[:200])

    elif perintah == "/analisa":

        kirim(chat_id, pesan_analisa())

    elif perintah.startswith("/candle"):

        bagian = teks.split()

        interval = "M5"

        if len(bagian) > 1:
            interval = bagian[1].upper()

        try:
            kirim(chat_id, pesan_candle(interval))

        except Exception as error:
            logging.exception("Candle error")
            kirim(chat_id, "CANDLE ERROR: " + str(error)[:200])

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

    logging.info("MASTER CALL AI PRO V2 STARTING")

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
# START
# =====================================

if __name__ == "__main__":
    main()
