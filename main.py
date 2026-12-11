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


# =========================================================
# INDICATORS
# =========================================================

def sma(values, period):
    if len(values) < period:
        raise ValueError("Data tidak cukup untuk SMA.")

    return sum(values[-period:]) / period


def atr(candles, period=14):
    values = []

    for i in range(1, len(candles)):
        cur = candles[i]
        prev = candles[i - 1]

        values.append(max(
            cur["high"] - cur["low"],
            abs(cur["high"] - prev["close"]),
            abs(cur["low"] - prev["close"])
        ))

    if not values:
        return 0.0

    selected = values[-period:]
    return sum(selected) / len(selected)


def get_trend(candles):
    closes = [c["close"] for c in candles]

    fast = sma(closes, 20)
    slow = sma(closes, 50)

    if fast > slow and closes[-1] > fast:
        return "BULLISH"

    if fast < slow and closes[-1] < fast:
        return "BEARISH"

    return "SIDEWAYS"


# =========================================================
# ICT / SMC - SWING STRUCTURE
# =========================================================

def get_pivots(candles, window=2):
    highs = []
    lows = []

    for i in range(window, len(candles) - window):
        high = candles[i]["high"]
        low = candles[i]["low"]

        if all(
            high > candles[j]["high"]
            for j in range(i - window, i + window + 1)
            if j != i
        ):
            highs.append((i, high))

        if all(
            low < candles[j]["low"]
            for j in range(i - window, i + window + 1)
            if j != i
        ):
            lows.append((i, low))

    return highs, lows


def get_structure(candles):
    highs, lows = get_pivots(candles)

    result = {
        "structure": "UNKNOWN",
        "bos": "NONE",
        "choch": "NOT_CONFIRMED",
        "last_swing_high": None,
        "last_swing_low": None
    }

    if len(highs) < 2 or len(lows) < 2:
        return result

    prev_high = highs[-2][1]
    last_high = highs[-1][1]
    prev_low = lows[-2][1]
    last_low = lows[-1][1]

    last_close = candles[-1]["close"]
    prev_close = candles[-2]["close"]

    result["last_swing_high"] = last_high
    result["last_swing_low"] = last_low

    if last_high > prev_high and last_low > prev_low:
        result["structure"] = "HH / HL"
        prior_direction = "BULLISH"

    elif last_high < prev_high and last_low < prev_low:
        result["structure"] = "LH / LL"
        prior_direction = "BEARISH"

    else:
        prior_direction = "SIDEWAYS"

    if last_close > last_high and prev_close <= last_high:
        result["bos"] = "BULLISH"

        if prior_direction == "BEARISH":
            result["choch"] = "BULLISH"

    elif last_close < last_low and prev_close >= last_low:
        result["bos"] = "BEARISH"

        if prior_direction == "BULLISH":
            result["choch"] = "BEARISH"

    return result


# =========================================================
# ICT - FAIR VALUE GAP
# =========================================================

def find_fvg(candles):
    start = max(2, len(candles) - 30)

    for i in range(len(candles) - 2, start - 1, -1):
        first = candles[i - 2]
        middle = candles[i - 1]
        third = candles[i]

        if first["high"] < third["low"]:
            zone_low = first["high"]
            zone_high = third["low"]

            mitigated = any(
                c["low"] <= zone_high
                for c in candles[i + 1:]
            )

            return {
                "type": "BULLISH",
                "low": zone_low,
                "high": zone_high,
                "mitigated": mitigated,
                "displacement": (
                    middle["close"] > middle["open"]
                )
            }

        if first["low"] > third["high"]:
            zone_low = third["high"]
            zone_high = first["low"]

            mitigated = any(
                c["high"] >= zone_low
                for c in candles[i + 1:]
            )

            return {
                "type": "BEARISH",
                "low": zone_low,
                "high": zone_high,
                "mitigated": mitigated,
                "displacement": (
                    middle["close"] < middle["open"]
                )
            }

    return None


# =========================================================
# ICT - LIQUIDITY SWEEP
# =========================================================

def find_liquidity(candles):
    recent = candles[-21:-1]
    last = candles[-1]

    if len(recent) < 10:
        return "NONE"

    prior_high = max(c["high"] for c in recent)
    prior_low = min(c["low"] for c in recent)

    if (
        last["high"] > prior_high
        and last["close"] < prior_high
    ):
        return "BUY-SIDE SWEPT"

    if (
        last["low"] < prior_low
        and last["close"] > prior_low
    ):
        return "SELL-SIDE SWEPT"

    return "NONE"


# =========================================================
# ICT - ORDER BLOCK
# =========================================================

def find_order_block(candles):
    volatility = atr(candles)

    if volatility <= 0:
        return None

    recent = candles[-30:]

    for i in range(len(recent) - 2, 0, -1):
        current = recent[i]
        following = recent[i + 1]

        body = abs(
            following["close"] - following["open"]
        )

        if (
            current["close"] < current["open"]
            and following["close"] > current["high"]
            and body >= volatility * 0.5
        ):
            mitigated = any(
                c["low"] <= current["high"]
                for c in recent[i + 2:]
            )

            return {
                "type": "BULLISH",
                "low": current["low"],
                "high": current["high"],
                "mitigated": mitigated
            }

        if (
            current["close"] > current["open"]
            and following["close"] < current["low"]
            and body >= volatility * 0.5
        ):
            mitigated = any(
                c["high"] >= current["low"]
                for c in recent[i + 2:]
            )

            return {
                "type": "BEARISH",
                "low": current["low"],
                "high": current["high"],
                "mitigated": mitigated
            }

    return None


# =========================================================
# MSNR
# =========================================================

def get_msnr(candles, volatility):
    highs, lows = get_pivots(candles)

    support = (
        min(x[1] for x in lows[-5:])
        if lows else candles[-1]["low"]
    )

    resistance = (
        max(x[1] for x in highs[-5:])
        if highs else candles[-1]["high"]
    )

    last = candles[-1]
    previous = candles[-2]

    tolerance = max(volatility * 0.20, 0.01)

    setup = "NONE"

    if last["close"] > resistance:
        setup = "BULLISH BREAKOUT"

    elif last["close"] < support:
        setup = "BEARISH BREAKOUT"

    elif (
        last["low"] < previous["low"]
        and last["close"] > previous["low"]
    ):
        setup = "BULLISH REJECTION"

    elif (
        last["high"] > previous["high"]
        and last["close"] < previous["high"]
    ):
        setup = "BEARISH REJECTION"

    recent = candles[-4:]
    breakout_retest = "NONE"

    if len(recent) >= 3:
        breakout = recent[-2]
        retest = recent[-1]

        if (
            breakout["close"] > resistance
            and abs(retest["low"] - resistance) <= tolerance
            and retest["close"] > resistance
        ):
            breakout_retest = "BULLISH BREAKOUT + RETEST"

        elif (
            breakout["close"] < support
            and abs(retest["high"] - support) <= tolerance
            and retest["close"] < support
        ):
            breakout_retest = "BEARISH BREAKOUT + RETEST"

    return support, resistance, setup, breakout_retest


# =========================================================
# SNIPER CANDLE
# =========================================================

def candle_confirmation(candles, direction):
    if len(candles) < 3:
        return False

    last = candles[-1]
    previous = candles[-2]

    candle_range = max(
        last["high"] - last["low"],
        1e-9
    )

    close_position = (
        last["close"] - last["low"]
    ) / candle_range

    if direction == "BULLISH":
        return (
            last["close"] > last["open"]
            and last["close"] > previous["close"]
            and close_position >= 0.65
        )

    if direction == "BEARISH":
        return (
            last["close"] < last["open"]
            and last["close"] < previous["close"]
            and close_position <= 0.35
        )

    return False


# =========================================================
# RISK GUARD
# =========================================================

def validate_pending_order(side, result):
    entry = result.get("pending_entry")
    sl = result.get("pending_sl")
    tp = result.get("pending_tp2")
    price = result.get("price")
    volatility = result.get("atr")

    if any(
        not finite_number(x)
        for x in (entry, sl, tp, price, volatility)
    ):
        return False, "LEVEL ORDER TIDAK LENGKAP ATAU TIDAK VALID."

    entry = float(entry)
    sl = float(sl)
    tp = float(tp)
    price = float(price)
    volatility = float(volatility)

    if min(entry, sl, tp, price) <= 0:
        return False, "HARGA HARUS LEBIH BESAR DARI NOL."

    if volatility <= 0:
        return False, "ATR TIDAK VALID."

    if side == "BUY":
        if not sl < price < entry < tp:
            return False, (
                "BUY STOP harus di atas harga dan SL di bawah entry."
            )

    elif side == "SELL":
        if not tp < entry < price < sl:
            return False, (
                "SELL STOP harus di bawah harga dan SL di atas entry."
            )

    else:
        return False, "ARAH ORDER TIDAK VALID."

    distance = abs(entry - price)

    if distance < volatility * MIN_PENDING_ATR_DISTANCE:
        return False, "Jarak pending terlalu dekat."

    if distance > volatility * MAX_PENDING_ATR_DISTANCE:
        return False, "Jarak pending terlalu jauh."

    risk = abs(entry - sl)
    reward = abs(tp - entry)

    if risk <= 0:
        return False, "RISIKO TIDAK VALID."

    rr = reward / risk

    if rr < MIN_RISK_REWARD:
        return False, "Risk Reward di bawah batas minimum."

    return True, f"RISK GUARD OK | RR 1:{rr:.2f}"


# =========================================================
# END OF PART 2
# =========================================================

# =========================================================
# MASTER CALL AI PRO V4.7.1
# PART 3/3 — ORDER ENGINE, ANALYSIS, TELEGRAM, MAIN LOOP
# DEMO ONLY — REAL EXECUTION LOCKED
# =========================================================

# ---------------------------------------------------------
# AUDIT HELPER
# ---------------------------------------------------------

def append_audit_event(event, details=""):
    AUDIT_LOG.append({
        "time": utc_now(),
        "event": str(event),
        "details": str(details)[:300]
    })
    del AUDIT_LOG[:-200]


# ---------------------------------------------------------
# ORDER COUNTER
# ---------------------------------------------------------

def count_open_orders():
    return sum(
        1 for order in PAPER_ORDERS
        if order.get("status") in ("PENDING", "OPEN")
    )


# ---------------------------------------------------------
# CREATE DEMO PENDING ORDER
# ---------------------------------------------------------

def create_sniper_pending(result):
    global NEXT_TICKET
    global LAST_AUTO_SIGNAL_ID
    global STATE_HEALTHY

    if not STATE_LOADED or not STATE_HEALTHY:
        return "⛔ ORDER DITOLAK: SAFETY STATE BELUM SEHAT."

    if TRADING_MODE != "DEMO":
        return "⛔ ORDER DITOLAK: HANYA MODE DEMO."

    if not isinstance(result, dict):
        return "⛔ DATA SIGNAL TIDAK VALID."

    signal = result.get("signal")
    if signal not in ("BUY", "SELL"):
        return "⛔ TIDAK ADA FINAL SIGNAL. NO TRADE."

    order_type = "BUY_STOP" if signal == "BUY" else "SELL_STOP"

    entry = safe_float(result.get("entry"))
    sl = safe_float(result.get("sl"))
    tp = safe_float(result.get("tp1"))
    lot = safe_float(MAX_LOT)
    price = safe_float(result.get("price"))

    candle_id = str(result.get("m5_candle_time", ""))
    signal_id = f"{signal}|{candle_id}"

    if not candle_id or candle_id == "None":
        return "⛔ WAKTU CANDLE TIDAK VALID."

    if signal_id in USED_SIGNAL_IDS:
        return "⚠️ SIGNAL SUDAH PERNAH DIPROSES. ORDER DUPLIKAT DITOLAK."

    if count_open_orders() >= 1:
        return "⚠️ MASIH ADA ORDER AKTIF. ORDER BARU DITOLAK."

    if not all(finite_number(x) for x in (entry, sl, tp, lot, price)):
        return "⛔ HARGA / LOT TIDAK VALID."

    if lot <= 0 or lot > MAX_LOT:
        return "⛔ LOT MELEBIHI BATAS RISIKO."

    if signal == "BUY":
        if not (sl < price < entry < tp):
            return "⛔ BUY STOP TIDAK VALID: SL < HARGA < ENTRY < TP."
    else:
        if not (tp < entry < price < sl):
            return "⛔ SELL STOP TIDAK VALID: TP < ENTRY < HARGA < SL."

    if not validate_pending_order(
        signal, entry, sl, tp, price
    ):
        return "⛔ VALIDASI PENDING ORDER GAGAL."

    # Snapshot untuk rollback jika penyimpanan gagal.
    old_orders = copy.deepcopy(PAPER_ORDERS)
    old_used_ids = set(USED_SIGNAL_IDS)
    old_ticket = NEXT_TICKET
    old_auto_id = LAST_AUTO_SIGNAL_ID

    order = {
        "ticket": int(NEXT_TICKET),
        "signal_id": signal_id,
        "candle_id": candle_id,
        "side": signal,
        "type": order_type,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "lot": lot,
        "status": "PENDING",
        "created_at": utc_now()
    }

    PAPER_ORDERS.append(order)
    USED_SIGNAL_IDS.add(signal_id)
    NEXT_TICKET += 1

    if AUTO_TRADING:
        LAST_AUTO_SIGNAL_ID = signal_id

    append_audit_event(
        "CREATE_DEMO_PENDING",
        f"{order_type} ticket={order['ticket']} entry={entry}"
    )

    if not save_safety_state():
        PAPER_ORDERS[:] = old_orders
        USED_SIGNAL_IDS.clear()
        USED_SIGNAL_IDS.update(old_used_ids)
        NEXT_TICKET = old_ticket
        LAST_AUTO_SIGNAL_ID = old_auto_id
        STATE_HEALTHY = False
        return "⛔ ORDER DIBATALKAN: GAGAL MENYIMPAN SAFETY STATE."

    return (
        "✅ SNIPER PENDING DEMO DIBUAT\n"
        f"Ticket: {order['ticket']}\n"
        f"Jenis: {order_type}\n"
        f"Entry: {entry}\n"
        f"SL: {sl}\n"
        f"TP: {tp}\n"
        f"Lot: {lot}\n"
        "Status: PENDING DEMO\n"
        "Real Execution: LOCKED"
    )


def create_order(side, order_type, result):
    expected_type = "BUY_STOP" if side == "BUY" else "SELL_STOP"

    if side not in ("BUY", "SELL"):
        return "⛔ SIDE ORDER TIDAK VALID."

    if order_type != expected_type:
        return "⛔ HANYA BUY STOP / SELL STOP YANG DIIZINKAN."

    if not isinstance(result, dict) or result.get("signal") != side:
        return "⛔ ORDER DITOLAK: SIGNAL TIDAK SESUAI."

    return create_sniper_pending(result)


# ---------------------------------------------------------
# PAPER ORDER SIMULATOR
# ---------------------------------------------------------

def update_paper_orders(candle):
    global STATE_HEALTHY

    if not STATE_LOADED or not STATE_HEALTHY:
        return []

    if not isinstance(candle, dict):
        return []

    high = safe_float(candle.get("high"))
    low = safe_float(candle.get("low"))
    candle_time = str(candle.get("time", ""))

    if not finite_number(high) or not finite_number(low):
        return []

    old_orders = copy.deepcopy(PAPER_ORDERS)
    events = []

    for order in PAPER_ORDERS:
        status = order.get("status")

        # Jangan aktifkan pending order pada candle
        # yang sudah terbentuk sebelum order dibuat.
        if status == "PENDING":
            if order.get("candle_id") == candle_time:
                continue

            entry = safe_float(order.get("entry"))

            if order.get("type") == "BUY_STOP" and high >= entry:
                order["status"] = "OPEN"
                order["opened_at"] = candle_time
                events.append(
                    f"🟢 BUY STOP TRIGGERED — Ticket {order['ticket']}"
                )
                continue

            if order.get("type") == "SELL_STOP" and low <= entry:
                order["status"] = "OPEN"
                order["opened_at"] = candle_time
                events.append(
                    f"🔴 SELL STOP TRIGGERED — Ticket {order['ticket']}"
                )
                continue

        elif status == "OPEN":
            sl = safe_float(order.get("sl"))
            tp = safe_float(order.get("tp"))

            hit_sl = low <= sl <= high
            hit_tp = low <= tp <= high

            if hit_sl and hit_tp:
                order["status"] = "REVIEW"
                order["closed_at"] = candle_time
                events.append(
                    f"⚠️ REVIEW — SL dan TP tersentuh pada candle yang sama. "
                    f"Ticket {order['ticket']}"
                )

            elif order.get("side") == "BUY":
                if low <= sl:
                    order["status"] = "CLOSED_SL"
                    order["closed_at"] = candle_time
                    events.append(
                        f"🔴 BUY DEMO SL — Ticket {order['ticket']}"
                    )
                elif high >= tp:
                    order["status"] = "CLOSED_TP"
                    order["closed_at"] = candle_time
                    events.append(
                        f"🟢 BUY DEMO TP — Ticket {order['ticket']}"
                    )

            elif order.get("side") == "SELL":
                if high >= sl:
                    order["status"] = "CLOSED_SL"
                    order["closed_at"] = candle_time
                    events.append(
                        f"🔴 SELL DEMO SL — Ticket {order['ticket']}"
                    )
                elif low <= tp:
                    order["status"] = "CLOSED_TP"
                    order["closed_at"] = candle_time
                    events.append(
                        f"🟢 SELL DEMO TP — Ticket {order['ticket']}"
                    )

    if events:
        append_audit_event("PAPER_ORDER_UPDATE", " | ".join(events))

        if not save_safety_state():
            PAPER_ORDERS[:] = old_orders
            STATE_HEALTHY = False
            return ["⛔ UPDATE ORDER GAGAL DISIMPAN. SAFETY LOCK AKTIF."]

    return events


# ---------------------------------------------------------
# CANCEL ORDERS
# ---------------------------------------------------------

def cancel_pending_orders():
    global STATE_HEALTHY

    if not STATE_LOADED or not STATE_HEALTHY:
        return 0

    old_orders = copy.deepcopy(PAPER_ORDERS)
    cancelled = 0

    for order in PAPER_ORDERS:
        if order.get("status") == "PENDING":
            order["status"] = "CANCELLED"
            order["cancelled_at"] = utc_now()
            cancelled += 1

    if cancelled:
        append_audit_event(
            "CANCEL_PENDING",
            f"Cancelled={cancelled}"
        )

        if not save_safety_state():
            PAPER_ORDERS[:] = old_orders
            STATE_HEALTHY = False
            return 0

    return cancelled


def cancel_all_orders():
    global STATE_HEALTHY

    if not STATE_LOADED or not STATE_HEALTHY:
        return "⛔ SAFETY STATE TIDAK SEHAT. PEMBATALAN DIKUNCI."

    old_orders = copy.deepcopy(PAPER_ORDERS)
    cancelled = 0

    for order in PAPER_ORDERS:
        if order.get("status") in ("PENDING", "OPEN"):
            order["status"] = "CANCELLED"
            order["cancelled_at"] = utc_now()
            cancelled += 1

    if cancelled:
        append_audit_event(
            "CANCEL_ALL",
            f"Cancelled={cancelled}"
        )

        if not save_safety_state():
            PAPER_ORDERS[:] = old_orders
            STATE_HEALTHY = False
            return "⛔ GAGAL MENYIMPAN PEMBATALAN. SAFETY LOCK AKTIF."

    return f"✅ {cancelled} ORDER DEMO DIBATALKAN."


# ---------------------------------------------------------
# ORDER REPORT
# ---------------------------------------------------------

def order_report():
    if not PAPER_ORDERS:
        return "BELUM ADA PAPER ORDER."

    lines = ["📋 MASTER CALL — ORDER REPORT"]

    for order in PAPER_ORDERS[-15:]:
        lines.append(
            f"\nTicket: {order.get('ticket')}"
            f"\nType: {order.get('type')}"
            f"\nEntry: {order.get('entry')}"
            f"\nSL: {order.get('sl')}"
            f"\nTP: {order.get('tp')}"
            f"\nLot: {order.get('lot')}"
            f"\nStatus: {order.get('status')}"
        )

    return "\n".join(lines)


# ---------------------------------------------------------
# MULTI-TIMEFRAME ANALYSIS
# ---------------------------------------------------------

def analyze():
    try:
        data = {}

        for tf in ("H4", "H1", "M15", "M5", "M1"):
            candles = get_candles(tf)

            if not candles or len(candles) < 30:
                return {
                    "signal": "NO TRADE",
                    "message": f"DATA {tf} TIDAK CUKUP."
                }

            data[tf] = candles

        h4 = get_trend(data["H4"])
        h1 = get_trend(data["H1"])
        m15 = get_trend(data["M15"])
        m5 = get_trend(data["M5"])
        m1 = get_trend(data["M1"])

        structure = get_structure(data["M5"])
        fvg = find_fvg(data["M5"])
        liquidity = find_liquidity(data["M5"])
        order_block = find_order_block(data["M5"])
        msnr = get_msnr(data["M5"])
        confirmation = candle_confirmation(data["M5"])

        last = data["M5"][-1]
        price = safe_float(last.get("close"))
        candle_time = str(last.get("time", ""))

        atr_value = safe_float(atr(data["M5"], 14))

        if not finite_number(price) or not finite_number(atr_value):
            return {
                "signal": "NO TRADE",
                "message": "HARGA ATAU ATR TIDAK VALID."
            }

        direction = "NONE"
        score = 0

        bullish_votes = sum(
            1 for value in (h4, h1, m15, m5, m1)
            if value == "BULLISH"
        )
        bearish_votes = sum(
            1 for value in (h4, h1, m15, m5, m1)
            if value == "BEARISH"
        )

        if bullish_votes >= 3:
            direction = "BULLISH"
            score += bullish_votes * 8

        elif bearish_votes >= 3:
            direction = "BEARISH"
            score += bearish_votes * 8

        if direction == "BULLISH":
            if structure in ("HH/HL", "BULLISH"):
                score += 15
            if confirmation == "BULLISH":
                score += 15
            if fvg and fvg.get("direction") == "BULLISH":
                score += 10
            if order_block and order_block.get("direction") == "BULLISH":
                score += 10
            if msnr and msnr.get("direction") == "BULLISH":
                score += 10

        elif direction == "BEARISH":
            if structure in ("LH/LL", "BEARISH"):
                score += 15
            if confirmation == "BEARISH":
                score += 15
            if fvg and fvg.get("direction") == "BEARISH":
                score += 10
            if order_block and order_block.get("direction") == "BEARISH":
                score += 10
            if msnr and msnr.get("direction") == "BEARISH":
                score += 10

        score = min(100, max(0, int(score)))

        signal = "NO TRADE"

        if direction == "BULLISH" and score >= MIN_CONFIDENCE:
            signal = "BUY"

        elif direction == "BEARISH" and score >= MIN_CONFIDENCE:
            signal = "SELL"

        # Pending entry menggunakan high/low candle M5
        # dan jarak ATR. Tidak menggunakan market order.
        recent_high = max(
            safe_float(c.get("high"))
            for c in data["M5"][-5:]
        )
        recent_low = min(
            safe_float(c.get("low"))
            for c in data["M5"][-5:]
        )

        if signal == "BUY":
            entry = recent_high + (atr_value * 0.10)
            sl = entry - (atr_value * 1.50)
            tp1 = entry + (atr_value * 1.50)
            tp2 = entry + (atr_value * 2.00)
            tp3 = entry + (atr_value * 3.00)

        elif signal == "SELL":
            entry = recent_low - (atr_value * 0.10)
            sl = entry + (atr_value * 1.50)
            tp1 = entry - (atr_value * 1.50)
            tp2 = entry - (atr_value * 2.00)
            tp3 = entry - (atr_value * 3.00)

        else:
            entry = sl = tp1 = tp2 = tp3 = 0.0

        # Proses candle M5 baru satu kali.
        global LAST_PROCESSED_M5_CANDLE
        global STATE_HEALTHY

        if candle_time and candle_time != LAST_PROCESSED_M5_CANDLE:
            if STATE_LOADED and STATE_HEALTHY:
                order_events = update_paper_orders(last)

                for event in order_events:
                    for chat_id in CHAT_IDS:
                        send_message(chat_id, event)

                previous_candle = LAST_PROCESSED_M5_CANDLE
                LAST_PROCESSED_M5_CANDLE = candle_time

                if not save_safety_state():
                    LAST_PROCESSED_M5_CANDLE = previous_candle
                    STATE_HEALTHY = False

        return {
            "signal": signal,
            "direction": direction,
            "score": score,
            "price": price,
            "entry": entry,
            "sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "h4": h4,
            "h1": h1,
            "m15": m15,
            "m5": m5,
            "m1": m1,
            "structure": structure,
            "fvg": fvg,
            "liquidity": liquidity,
            "order_block": order_block,
            "msnr": msnr,
            "confirmation": confirmation,
            "atr": atr_value,
            "m5_candle_time": candle_time
        }

    except Exception as exc:
        logging.exception("ANALYSIS ERROR")
        return {
            "signal": "NO TRADE",
            "message": f"ANALYSIS ERROR: {str(exc)[:150]}"
        }


# ---------------------------------------------------------
# ANALYSIS MESSAGE
# ---------------------------------------------------------

def format_analysis(result):
    if not isinstance(result, dict):
        return "⛔ ANALYSIS RESULT TIDAK VALID."

    if result.get("message"):
        return f"⚠️ {result['message']}"

    return (
        "🔥 MASTER CALL AI PRO V4.7.1\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"MARKET: {TWELVE_DATA_SYMBOL}\n"
        f"PRICE: {result.get('price')}\n"
        f"SIGNAL: {result.get('signal')}\n"
        f"SCORE: {result.get('score')}/100\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "MULTI TIMEFRAME\n"
        f"H4: {result.get('h4')}\n"
        f"H1: {result.get('h1')}\n"
        f"M15: {result.get('m15')}\n"
        f"M5: {result.get('m5')}\n"
        f"M1: {result.get('m1')}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "ICT / SMC / MSNR\n"
        f"STRUCTURE: {result.get('structure')}\n"
        f"FVG: {result.get('fvg')}\n"
        f"LIQUIDITY: {result.get('liquidity')}\n"
        f"ORDER BLOCK: {result.get('order_block')}\n"
        f"MSNR: {result.get('msnr')}\n"
        f"CANDLE: {result.get('confirmation')}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"ENTRY: {result.get('entry')}\n"
        f"STOP LOSS: {result.get('sl')}\n"
        f"TP1: {result.get('tp1')}\n"
        f"TP2: {result.get('tp2')}\n"
        f"TP3: {result.get('tp3')}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "MODE: DEMO ONLY\n"
        "REAL EXECUTION: LOCKED\n"
        "Catatan: SCORE adalah skor aturan, bukan "
        "jaminan probabilitas profit."
    )


# ---------------------------------------------------------
# BOT STATUS
# ---------------------------------------------------------

def status_report():
    return (
        "🔥 MASTER CALL AI PRO V4.7.1\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "BOT: ONLINE\n"
        f"MARKET: {TWELVE_DATA_SYMBOL}\n"
        f"MODE: {TRADING_MODE}\n"
        f"AUTO TRADING: {'ON' if AUTO_TRADING else 'OFF'}\n"
        f"STATE LOADED: {STATE_LOADED}\n"
        f"STATE HEALTHY: {STATE_HEALTHY}\n"
        f"ACTIVE PAPER ORDERS: {count_open_orders()}\n"
        f"TOTAL PAPER ORDERS: {len(PAPER_ORDERS)}\n"
        f"MAX LOT: {MAX_LOT}\n"
        "MARKET ORDER: DISABLED\n"
        "REAL EXECUTION: LOCKED\n"
        "RISK GUARD: ACTIVE\n"
        "ANTI DUPLICATE: ACTIVE\n"
        "M5 CANDLE GUARD: ACTIVE\n"
        "PERSISTENT SAFETY: ACTIVE"
    )


# ---------------------------------------------------------
# TELEGRAM COMMAND HANDLER
# ---------------------------------------------------------

def handle_message(message):
    global AUTO_TRADING
    global TRADING_MODE
    global LAST_AUTO_SIGNAL

    chat_id = message.get("chat", {}).get("id")
    text_in = message.get("text", "")

    if not chat_id or not text_in:
        return

    if chat_id not in CHAT_IDS:
        CHAT_IDS.append(chat_id)

    command = text_in.strip().lower()

    if command.startswith("/start"):
        send_message(
            chat_id,
            "🔥 MASTER CALL AI PRO V4.7.1\n"
            "Bot aktif dalam mode DEMO.\n\n"
            "/analisa — Analisis XAUUSD\n"
            "/status — Status bot\n"
            "/demo — Mode demo\n"
            "/real — Status real execution\n"
            "/auto_on — Aktifkan auto demo\n"
            "/auto_off — Matikan auto\n"
            "/buystop — Buat BUY STOP demo\n"
            "/sellstop — Buat SELL STOP demo\n"
            "/orders — Daftar order demo\n"
            "/cancel — Batalkan pending demo\n"
            "/stopall — Matikan auto dan batalkan order"
        )
        return

    if command.startswith("/status"):
        send_message(chat_id, status_report())
        return

    if command.startswith("/demo"):
        TRADING_MODE = "DEMO"
        send_message(chat_id, "✅ MODE DEMO AKTIF. REAL EXECUTION TETAP LOCKED.")
        return

    if command.startswith("/real"):
        send_message(
            chat_id,
            "🔒 REAL MODE TERKUNCI.\n"
            "MT5 bridge belum tervalidasi. Tidak ada transaksi broker."
        )
        return

    if command.startswith("/analisa"):
        result = analyze()
        send_message(chat_id, format_analysis(result))
        return

    if command.startswith("/auto_on"):
        if not STATE_LOADED or not STATE_HEALTHY:
            send_message(
                chat_id,
                "⛔ AUTO DITOLAK: SAFETY STATE BELUM SEHAT."
            )
            return

        if TRADING_MODE != "DEMO":
            send_message(chat_id, "⛔ AUTO HANYA BOLEH DI MODE DEMO.")
            return

        AUTO_TRADING = True
        send_message(
            chat_id,
            "✅ AUTO DEMO ON.\n"
            "Hanya BUY STOP / SELL STOP.\n"
            "Market order tetap disabled.\n"
            "Real execution tetap locked."
        )
        return

    if command.startswith("/auto_off"):
        AUTO_TRADING = False
        LAST_AUTO_SIGNAL = None
        send_message(chat_id, "🛑 AUTO TRADING OFF.")
        return

    if command.startswith("/buystop"):
        result = analyze()
        if result.get("signal") != "BUY":
            send_message(
                chat_id,
                "⛔ BUY STOP DITOLAK.\n"
                "Belum ada FINAL BUY SIGNAL."
            )
            return

        send_message(
            chat_id,
            create_order("BUY", "BUY_STOP", result)
        )
        return

    if command.startswith("/sellstop"):
        result = analyze()
        if result.get("signal") != "SELL":
            send_message(
                chat_id,
                "⛔ SELL STOP DITOLAK.\n"
                "Belum ada FINAL SELL SIGNAL."
            )
            return

        send_message(
            chat_id,
            create_order("SELL", "SELL_STOP", result)
        )
        return

    if command.startswith("/orders"):
        send_message(chat_id, order_report())
        return

    if command.startswith("/cancel"):
        cancelled = cancel_pending_orders()
        send_message(
            chat_id,
            f"Pembatalan pending order: {cancelled}"
        )
        return

    if command.startswith("/stopall"):
        AUTO_TRADING = False
        LAST_AUTO_SIGNAL = None
        result = cancel_all_orders()
        send_message(chat_id, "🛑 AUTO OFF\n" + result)
        return

    if command.startswith("/audit"):
        lines = ["🧾 AUDIT LOG"]
        for item in AUDIT_LOG[-15:]:
            lines.append(
                f"{item.get('time')} | "
                f"{item.get('event')} | "
                f"{item.get('details')}"
            )
        send_message(chat_id, "\n".join(lines))
        return

    if command.startswith("/buy") or command.startswith("/sell"):
        send_message(
            chat_id,
            "⛔ MARKET ORDER DINONAKTIFKAN.\n"
            "Gunakan BUY STOP / SELL STOP hanya setelah "
            "FINAL SIGNAL terkonfirmasi."
        )
        return

    send_message(chat_id, "Perintah tidak dikenal. Ketik /start.")


# ---------------------------------------------------------
# TELEGRAM UPDATE POLLING
# ---------------------------------------------------------

def poll_telegram_updates():
    global LAST_UPDATE_ID

    try:
        response = telegram(
            "getUpdates",
            {
                "offset": LAST_UPDATE_ID + 1,
                "timeout": 20
            }
        )

        if not isinstance(response, dict):
            return

        for update in response.get("result", []):
            LAST_UPDATE_ID = max(
                LAST_UPDATE_ID,
                int(update.get("update_id", 0))
            )

            message = update.get("message")
            if message:
                handle_message(message)

    except Exception:
        logging.exception("TELEGRAM POLLING ERROR")


# ---------------------------------------------------------
# AUTO ANALYSIS LOOP
# ---------------------------------------------------------

def auto_analysis_cycle():
    global LAST_AUTO_SIGNAL
    global LAST_AUTO_SIGNAL_ID

    if not CHAT_IDS:
        return

    result = analyze()

    if result.get("message"):
        return

    signal = result.get("signal", "NO TRADE")
    signal_id = (
        f"{signal}|{result.get('m5_candle_time', '')}"
    )

    # Kirim pemberitahuan ketika sinyal berubah.
    if signal != LAST_AUTO_SIGNAL:
        LAST_AUTO_SIGNAL = signal

        for chat_id in CHAT_IDS:
            send_message(
                chat_id,
                format_analysis(result)
            )

    # Batalkan pending order yang sudah tidak sesuai.
    if STATE_LOADED and STATE_HEALTHY:
        for order in PAPER_ORDERS:
            if order.get("status") != "PENDING":
                continue

            if (
                order.get("side") == "BUY"
                and signal != "BUY"
            ) or (
                order.get("side") == "SELL"
                and signal != "SELL"
            ):
                cancel_pending_orders()
                break

    # Auto order hanya untuk FINAL SIGNAL.
    if (
        AUTO_TRADING
        and TRADING_MODE == "DEMO"
        and STATE_LOADED
        and STATE_HEALTHY
        and signal in ("BUY", "SELL")
        and signal_id != LAST_AUTO_SIGNAL_ID
    ):
        response = create_sniper_pending(result)

        if "SNIPER PENDING DEMO DIBUAT" in response:
            for chat_id in CHAT_IDS:
                send_message(chat_id, response)

        elif "SUDAH PERNAH DIPROSES" not in response:
            for chat_id in CHAT_IDS:
                send_message(chat_id, response)


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():
    logging.info(
        "Starting MASTER CALL AI PRO %s",
        VERSION
    )

    # Load safety state sebelum menerima perintah.
    load_safety_state()

    try:
        telegram(
            "deleteWebhook",
            {"drop_pending_updates": "false"}
        )
    except Exception:
        logging.exception("DELETE WEBHOOK ERROR")

    try:
        telegram("getMe")
    except Exception:
        logging.exception("TELEGRAM CONNECTION ERROR")

    last_auto_run = 0

    logging.info("MASTER CALL AI PRO ONLINE")

    while True:
        try:
            poll_telegram_updates()

            now = time.time()

            if now - last_auto_run >= AUTO_INTERVAL_SECONDS:
                last_auto_run = now

                try:
                    auto_analysis_cycle()
                except Exception:
                    logging.exception("AUTO ANALYSIS ERROR")

            time.sleep(1)

        except KeyboardInterrupt:
            logging.info("BOT STOPPED")
            break

        except Exception:
            logging.exception("MAIN LOOP ERROR")
            time.sleep(5)


if __name__ == "__main__":
    main()

# =========================================================
# END OF MASTER CALL AI PRO V4.7.1
# =========================================================
