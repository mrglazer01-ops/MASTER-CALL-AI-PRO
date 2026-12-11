import os
import time
import json
import math
import copy
import logging
import urllib.parse
import urllib.request
import urllib.error

from datetime import datetime, timezone

# =========================================================
# MASTER CALL AI PRO V4.7.1
# ICT + SMC + MSNR + SNIPER + RISK GUARD
# PERSISTENT SAFETY + AUDIT + ANTI DUPLICATE
# DEMO ONLY - REAL EXECUTION LOCKED
# =========================================================

VERSION = "V4.7.1"

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
API_KEY = os.getenv("TWELVE_DATA_API_KEY")
SYMBOL = os.getenv("TWELVE_DATA_SYMBOL", "XAU/USD")

AUTO_INTERVAL = max(
    300, int(os.getenv("AUTO_INTERVAL_SECONDS", "300"))
)

MIN_CONFIDENCE = max(
    50, min(100, int(os.getenv("MIN_CONFIDENCE", "75")))
)

TIMEFRAMES = {
    "H4": "4h",
    "H1": "1h",
    "M15": "15min",
    "M5": "5min",
    "M1": "1min",
}

CACHE_TTL = {
    "1min": 60,
    "5min": 60,
    "15min": 60,
    "1h": 300,
    "4h": 900,
}

API_RETRY_DELAYS = [2, 4, 8]
CANDLE_CACHE = {}

CHAT_IDS = set()
LAST_UPDATE_ID = 0
LAST_ALERT = {}
LAST_AUTO_SIGNAL = None
LAST_AUTO_SIGNAL_ID = None

TRADING_MODE = "DEMO"
AUTO_TRADING = False
MT5_CONNECTED = False

MAX_LOT = 0.01
MAX_OPEN_POSITIONS = 1

PAPER_ORDERS = []
NEXT_TICKET = 1000

LAST_PROCESSED_M5_CANDLE = None

MIN_PENDING_ATR_DISTANCE = 0.10
MAX_PENDING_ATR_DISTANCE = 2.00
MIN_RISK_REWARD = 1.50

# PENTING:
# Tetap gunakan nama file V4.7 agar data lama tidak hilang.
STATE_FILE = "mastercall_v47_state.json"

USED_SIGNAL_IDS = set()
AUDIT_LOG = []

STATE_LOADED = False
STATE_HEALTHY = False

VALID_ORDER_STATUSES = {
    "PENDING",
    "OPEN",
    "CLOSED",
    "CLOSED_SL",
    "CLOSED_TP",
    "CANCELLED",
    "REVIEW"
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


class RateLimitError(Exception):
    pass


if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur.")

if not API_KEY:
    raise RuntimeError("TWELVE_DATA_API_KEY belum diatur.")


# =========================================================
# BASIC HELPERS
# =========================================================

def utc_now():
    return datetime.now(timezone.utc).isoformat()


def finite_number(value):
    try:
        number = float(value)
        return math.isfinite(number)
    except (TypeError, ValueError):
        return False


def safe_float(value, default=None):
    if finite_number(value):
        return float(value)
    return default


def valid_order_record(order):
    if not isinstance(order, dict):
        return False

    required = (
        "ticket", "side", "type",
        "entry", "sl", "tp", "lot", "status"
    )

    if not all(key in order for key in required):
        return False

    if order["side"] not in ("BUY", "SELL"):
        return False

    if order["type"] not in ("BUY STOP", "SELL STOP"):
        return False

    if order["status"] not in VALID_ORDER_STATUSES:
        return False

    if order["type"] != order["side"] + " STOP":
        return False

    for key in ("entry", "sl", "tp", "lot"):
        if not finite_number(order[key]):
            return False

    if float(order["entry"]) <= 0:
        return False

    if float(order["lot"]) <= 0 or float(order["lot"]) > MAX_LOT:
        return False

    if order["side"] == "BUY":
        if not float(order["sl"]) < float(order["entry"]) < float(order["tp"]):
            return False
    else:
        if not float(order["tp"]) < float(order["entry"]) < float(order["sl"]):
            return False

    try:
        ticket = int(order["ticket"])
        if ticket < 1:
            return False
    except (TypeError, ValueError):
        return False

    return True


# =========================================================
# PERSISTENT SAFETY - V4.7.1
# =========================================================

def save_safety_state():
    global STATE_HEALTHY

    state = {
        "version": VERSION,
        "saved_at": utc_now(),
        "last_processed_m5": LAST_PROCESSED_M5_CANDLE,
        "next_ticket": NEXT_TICKET,
        "paper_orders": PAPER_ORDERS,
        "used_signal_ids": sorted(USED_SIGNAL_IDS)[-500:],
        "last_auto_signal_id": LAST_AUTO_SIGNAL_ID,
        "audit_log": AUDIT_LOG[-200:]
    }

    temp_file = STATE_FILE + ".tmp"

    try:
        with open(temp_file, "w", encoding="utf-8") as file:
            json.dump(state, file, indent=2, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temp_file, STATE_FILE)

        STATE_HEALTHY = True
        return True

    except Exception:
        STATE_HEALTHY = False
        logging.exception(
            "SAFETY STATE SAVE FAILED - ORDER ENGINE LOCKED"
        )

        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            logging.exception("Gagal membersihkan file sementara.")

        return False


def load_safety_state():
    global LAST_PROCESSED_M5_CANDLE
    global NEXT_TICKET, PAPER_ORDERS
    global USED_SIGNAL_IDS
    global STATE_LOADED, STATE_HEALTHY
    global AUDIT_LOG, LAST_AUTO_SIGNAL_ID

    STATE_LOADED = False
    STATE_HEALTHY = False

    if not os.path.exists(STATE_FILE):
        logging.info("State V4.7 belum ada. Membuat state baru.")

        PAPER_ORDERS = []
        USED_SIGNAL_IDS = set()
        AUDIT_LOG = []
        NEXT_TICKET = 1000
        LAST_PROCESSED_M5_CANDLE = None
        LAST_AUTO_SIGNAL_ID = None

        STATE_LOADED = True

        if not save_safety_state():
            STATE_LOADED = False
            STATE_HEALTHY = False
            logging.error("State awal gagal dibuat. Order dikunci.")
            return False

        return True

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            raise ValueError("Format state bukan dictionary.")

        orders = state.get("paper_orders", [])
        signals = state.get("used_signal_ids", [])
        audit = state.get("audit_log", [])

        if not isinstance(orders, list):
            raise ValueError("paper_orders bukan list.")

        if not isinstance(signals, list):
            raise ValueError("used_signal_ids bukan list.")

        if not isinstance(audit, list):
            audit = []

        valid_orders = []
        tickets = set()

        for order in orders:
            if not valid_order_record(order):
                raise ValueError(
                    "Ada data order tidak valid. State dikunci."
                )

            ticket = int(order["ticket"])

            if ticket in tickets:
                raise ValueError("Nomor ticket ganda ditemukan.")

            tickets.add(ticket)
            valid_orders.append(order)

        next_ticket = int(state.get("next_ticket", 1000))

        if next_ticket < 1000:
            raise ValueError("next_ticket tidak valid.")

        if tickets and next_ticket <= max(tickets):
            next_ticket = max(tickets) + 1

        LAST_PROCESSED_M5_CANDLE = state.get(
            "last_processed_m5"
        )

        NEXT_TICKET = next_ticket
        PAPER_ORDERS = valid_orders

        USED_SIGNAL_IDS = set(
            str(item) for item in signals[-500:]
        )

        AUDIT_LOG = [
            item for item in audit[-200:]
            if isinstance(item, dict)
        ]

        LAST_AUTO_SIGNAL_ID = state.get(
            "last_auto_signal_id"
        )

        STATE_LOADED = True

        # Simpan ulang dengan skema V4.7.1.
        # File V4.7 asli tetap dipakai dan tidak dibuang.
        if not save_safety_state():
            STATE_LOADED = False
            STATE_HEALTHY = False
            return False

        logging.info(
            "STATE RESTORED: %s orders | %s signal IDs",
            len(PAPER_ORDERS),
            len(USED_SIGNAL_IDS)
        )

        return True

    except Exception:
        STATE_LOADED = False
        STATE_HEALTHY = False

        logging.exception(
            "STATE RECOVERY FAILED - ALL ORDER FUNCTIONS LOCKED"
        )

        return False


def audit_event(event, details=None):
    AUDIT_LOG.append({
        "time": utc_now(),
        "event": str(event),
        "details": str(details or "")[:300]
    })

    if len(AUDIT_LOG) > 200:
        del AUDIT_LOG[:-200]

    return save_safety_state()


# =========================================================
# TELEGRAM
# =========================================================

def telegram(method, data=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"

    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(data or {}).encode(),
        headers={
            "User-Agent": f"MasterCallAIPro/{VERSION}"
        }
    )

    with urllib.request.urlopen(req, timeout=30) as response:
        result = json.loads(response.read().decode())

    if not result.get("ok"):
        raise RuntimeError(str(result))

    return result


def send_message(chat_id, message, keyboard=True):
    data = {
        "chat_id": chat_id,
        "text": str(message)[:4000]
    }

    if keyboard:
        markup = {
            "keyboard": [
                ["📊 ANALISA", "📋 STATUS"],
                ["🟢 DEMO MODE", "🔴 REAL MODE"],
                ["🎯 SNIPER AUTO ON", "⛔ AUTO OFF"],
                ["🔵 BUY STOP", "🔴 SELL STOP"],
                ["📂 OPEN ORDERS", "❌ CANCEL ALL"],
                ["🛑 STOP ALL"]
            ],
            "resize_keyboard": True
        }

        data["reply_markup"] = json.dumps(markup)

    telegram("sendMessage", data)


# =========================================================
# MARKET DATA - HTTP 429 PROTECTION
# =========================================================

def request_json(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"MasterCallAIPro/{VERSION}"
        }
    )

    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                data = json.loads(response.read().decode())

            message = str(data.get("message", "")).lower()
            code = str(data.get("code", ""))

            if (
                code == "429"
                or "too many requests" in message
                or "rate limit" in message
            ):
                raise RateLimitError(
                    data.get("message", "API rate limit.")
                )

            if data.get("status") == "error":
                raise RuntimeError(
                    data.get("message", "API error.")
                )

            return data

        except urllib.error.HTTPError as error:
            if error.code != 429:
                raise

            if attempt >= 3:
                raise RateLimitError(
                    "HTTP 429. Batas retry tercapai."
                )

            retry_after = error.headers.get("Retry-After")

            try:
                delay = (
                    min(60, max(1, int(retry_after)))
                    if retry_after
                    else API_RETRY_DELAYS[attempt]
                )
            except (ValueError, TypeError):
                delay = API_RETRY_DELAYS[attempt]

            logging.warning(
                "HTTP 429. Retry %s, tunggu %s detik.",
                attempt + 1, delay
            )
            time.sleep(delay)

        except RateLimitError:
            if attempt >= 3:
                raise

            delay = API_RETRY_DELAYS[attempt]

            logging.warning(
                "API rate limit. Retry dalam %s detik.",
                delay
            )
            time.sleep(delay)

    raise RateLimitError("API tidak tersedia.")


def get_candles(interval):
    now = time.monotonic()
    cached = CANDLE_CACHE.get(interval)

    if cached:
        age = now - cached["time"]
        ttl = CACHE_TTL.get(interval, 60)

        if age < ttl:
            logging.info(
                "CACHE HIT %s | %.1f detik",
                interval, age
            )
            return cached["candles"]

    logging.info("API REQUEST %s", interval)

    data = request_json(
        "https://api.twelvedata.com/time_series",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "outputsize": 100,
            "timezone": "UTC",
            "apikey": API_KEY
        }
    )

    if "values" not in data:
        raise RuntimeError(
            data.get("message", "Data candle tidak tersedia.")
        )

    candles = []

    for row in reversed(data["values"]):
        candle = {
            "time": row["datetime"],
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"])
        }

        values = (
            candle["open"],
            candle["high"],
            candle["low"],
            candle["close"]
        )

        if not all(math.isfinite(x) for x in values):
            raise ValueError("Harga candle tidak valid.")

        if candle["high"] < candle["low"]:
            raise ValueError("High lebih rendah daripada Low.")

        candles.append(candle)

    if len(candles) < 60:
        raise RuntimeError(
            f"Data {interval} kurang dari 60 candle."
        )

    # Abaikan candle terakhir yang mungkin masih berjalan.
    candles = candles[:-1]

    if len(candles) < 50:
        raise RuntimeError(
            "Candle tertutup tidak mencukupi."
        )

    CANDLE_CACHE[interval] = {
        "time": time.monotonic(),
        "candles": candles
    }

    return candles
