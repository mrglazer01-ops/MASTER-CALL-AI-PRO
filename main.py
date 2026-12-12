import os
import time
import json
import logging
import urllib.parse
import urllib.request
import urllib.error
import hmac
import math
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone

# =========================================================
# MASTER CALL AI PRO V4.7
# ICT + SMC + MSNR + SNIPER + RISK GUARD
# PERSISTENT SAFETY + ANTI DUPLICATE
# DEMO ONLY - REAL EXECUTION LOCKED
# =========================================================

VERSION = "V4.8.1"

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

# V4.7 PERSISTENT SAFETY
STATE_FILE = "mastercall_v47_state.json"
USED_SIGNAL_IDS = set()
STATE_LOADED = False
STATE_HEALTHY = False

# TradingView -> webhook -> antrean validasi AI (tidak pernah langsung order)
TRADINGVIEW_WEBHOOK_SECRET = os.getenv("TRADINGVIEW_WEBHOOK_SECRET", "")
WEBHOOK_HOST = "0.0.0.0"
WEBHOOK_PORT = int(os.getenv("PORT", "8080"))
WEBHOOK_QUEUE = queue.Queue(maxsize=100)
WEBHOOK_SEEN_IDS = set()
WEBHOOK_LOCK = threading.Lock()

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
# V4.7 PERSISTENT STATE
# =========================================================

def save_safety_state():
    global STATE_HEALTHY
    state = {
        "version": VERSION,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "last_processed_m5": LAST_PROCESSED_M5_CANDLE,
        "next_ticket": NEXT_TICKET,
        "paper_orders": PAPER_ORDERS,
        "used_signal_ids": sorted(USED_SIGNAL_IDS)[-500:]
    }

    temp_file = STATE_FILE + ".tmp"

    try:
        with open(temp_file, "w") as file:
            json.dump(state, file, indent=2)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temp_file, STATE_FILE)
        STATE_HEALTHY = True
        return True

    except Exception:
        STATE_HEALTHY = False
        logging.exception("Gagal menyimpan safety state")
        return False


def load_safety_state():
    global LAST_PROCESSED_M5_CANDLE
    global NEXT_TICKET, PAPER_ORDERS
    global USED_SIGNAL_IDS, STATE_LOADED, STATE_HEALTHY

    if not os.path.exists(STATE_FILE):
        STATE_LOADED = True
        STATE_HEALTHY = save_safety_state()
        logging.info("Safety state baru diinisialisasi: healthy=%s", STATE_HEALTHY)
        return

    try:
        with open(STATE_FILE, "r") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            raise ValueError("Format state tidak valid")

        orders = state.get("paper_orders", [])
        signals = state.get("used_signal_ids", [])

        if not isinstance(orders, list):
            raise ValueError("paper_orders bukan list")

        if not isinstance(signals, list):
            raise ValueError("used_signal_ids bukan list")

        valid_statuses = {
            "PENDING",
            "OPEN",
            "CLOSED",
            "CLOSED_SL",
            "CLOSED_TP",
            "CANCELLED",
            "REVIEW"
        }

        valid_orders = []
        seen_tickets = set()

        for order in orders:
            if not isinstance(order, dict):
                raise ValueError("Record paper order bukan object")

            if order.get("status") not in valid_statuses:
                raise ValueError("Status paper order tidak valid")

            required = (
                "ticket", "side", "type",
                "entry", "sl", "tp", "lot"
            )

            if not all(key in order for key in required):
                raise ValueError("Field paper order tidak lengkap")

            if order.get("side") not in ("BUY", "SELL"):
                raise ValueError("Side paper order tidak valid")
            expected_type = order["side"] + " STOP"
            if order.get("type") != expected_type:
                raise ValueError("Tipe order bukan pending STOP yang valid")
            ticket = int(order["ticket"])
            if ticket <= 0 or ticket in seen_tickets:
                raise ValueError("Ticket order duplikat/tidak valid")
            seen_tickets.add(ticket)
            for field in ("entry", "sl", "tp", "lot"):
                value = float(order[field])
                if not math.isfinite(value):
                    raise ValueError("Nilai order tidak finite")
            if float(order["lot"]) <= 0 or float(order["lot"]) > MAX_LOT:
                raise ValueError("Lot order melewati batas")
            if order["side"] == "BUY" and not float(order["sl"]) < float(order["entry"]) < float(order["tp"]):
                raise ValueError("Level BUY STOP tidak valid")
            if order["side"] == "SELL" and not float(order["tp"]) < float(order["entry"]) < float(order["sl"]):
                raise ValueError("Level SELL STOP tidak valid")
            valid_orders.append(order)

        LAST_PROCESSED_M5_CANDLE = state.get(
            "last_processed_m5"
        )

        NEXT_TICKET = max(
            1000,
            int(state.get("next_ticket", 1000))
        )

        PAPER_ORDERS = valid_orders
        USED_SIGNAL_IDS = set(
            str(item) for item in signals[-500:]
        )

        STATE_LOADED = True
        STATE_HEALTHY = True

        logging.info(
            "V4.8.1 safety state restored: %s orders, %s signal IDs",
            len(PAPER_ORDERS),
            len(USED_SIGNAL_IDS)
        )

    except Exception:
        STATE_LOADED = False
        STATE_HEALTHY = False
        logging.exception(
            "SAFETY STATE ERROR - ORDER ENGINE LOCKED"
        )


# =========================================================
# TELEGRAM
# =========================================================

def telegram(method, data=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"

    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(data or {}).encode()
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
        headers={"User-Agent": "MasterCallAIPro/4.7"}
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
                "API rate limit. Retry dalam %s detik.", delay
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
            logging.info("CACHE HIT %s | %.1f detik", interval, age)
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
        candles.append({
            "time": row["datetime"],
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"])
        })

    if len(candles) < 60:
        raise RuntimeError(
            f"Data {interval} kurang dari 60 candle."
        )

    # Abaikan candle terakhir yang mungkin masih berjalan
    candles = candles[:-1]

    if len(candles) < 50:
        raise RuntimeError("Candle tertutup tidak mencukupi.")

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

    if last["high"] > prior_high and last["close"] < prior_high:
        return "BUY-SIDE SWEPT"

    if last["low"] < prior_low and last["close"] > prior_low:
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

        body = abs(following["close"] - following["open"])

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

    candle_range = max(last["high"] - last["low"], 1e-9)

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
        x is None
        for x in (entry, sl, tp, price, volatility)
    ):
        return False, "LEVEL ORDER TIDAK LENGKAP."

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
# DEMO ORDER ENGINE - V4.7
# =========================================================

def count_open_orders():
    return sum(
        1 for order in PAPER_ORDERS
        if order.get("status") in ("OPEN", "PENDING")
    )


def create_order(side, order_type, result):
    if not STATE_LOADED or not STATE_HEALTHY:
        return "ORDER DIKUNCI: SAFETY STATE BELUM VALID/HEALTHY."

    if TRADING_MODE != "DEMO":
        return "REAL MODE BELUM TERSEDIA."

    expected = (
        "CONFIRMED BUY"
        if side == "BUY"
        else "CONFIRMED SELL"
    )

    if result.get("signal") != expected:
        return (
            f"ORDER DITOLAK: FINAL SIGNAL harus {expected}. "
            f"Saat ini: {result.get('signal', 'UNKNOWN')}."
        )

    if order_type != side + " STOP":
        return "ORDER DITOLAK: Hanya pending STOP searah sinyal."

    return create_sniper_pending(result)


def create_sniper_pending(result):
    global NEXT_TICKET

    if not STATE_LOADED or not STATE_HEALTHY:
        return "ORDER DIKUNCI: SAFETY STATE BELUM VALID/HEALTHY."

    if TRADING_MODE != "DEMO":
        return "REAL MODE TERKUNCI."

    signal = result.get("signal")

    if signal not in ("CONFIRMED BUY", "CONFIRMED SELL"):
        return "TIDAK ADA FINAL SIGNAL. Pending tidak dibuat."

    candle_id = result.get("m5_candle_time")

    if not candle_id:
        return "DITOLAK: Identitas candle M5 tidak tersedia."

    signal_id = f"{signal}|{candle_id}"

    if signal_id in USED_SIGNAL_IDS:
        return (
            "DITOLAK: Sinyal candle M5 ini sudah pernah diproses."
        )

    if count_open_orders() >= MAX_OPEN_POSITIONS:
        return "DITOLAK: Maksimal satu order aktif."

    side = "BUY" if signal == "CONFIRMED BUY" else "SELL"

    valid, reason = validate_pending_order(side, result)

    if not valid:
        return "RISK GUARD: " + reason

    entry = result["pending_entry"]
    sl = result["pending_sl"]
    tp = result["pending_tp2"]

    order_type = side + " STOP"

    order = {
        "ticket": NEXT_TICKET,
        "signal_id": signal_id,
        "candle_id": candle_id,
        "side": side,
        "type": order_type,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "lot": MAX_LOT,
        "status": "PENDING",
        "created_at": datetime.now(timezone.utc).isoformat()
    }

    PAPER_ORDERS.append(order)
    USED_SIGNAL_IDS.add(signal_id)
    NEXT_TICKET += 1

    if not save_safety_state():
        # Fail closed: jangan teruskan order jika state gagal disimpan.
        PAPER_ORDERS.pop()
        USED_SIGNAL_IDS.discard(signal_id)
        NEXT_TICKET -= 1
        return "ORDER DIBATALKAN: GAGAL MENYIMPAN SAFETY STATE."

    return (
        "SNIPER PENDING DEMO DIBUAT\n"
        f"TICKET: {order['ticket']}\n"
        f"TYPE: {order_type}\n"
        f"LOT: {MAX_LOT}\n"
        f"ENTRY: {entry:.2f}\n"
        f"SL: {sl:.2f}\n"
        f"TP: {tp:.2f} (TP2)\n"
        "STATUS: PENDING\n"
        f"{reason}\n\n"
        "SIMULASI INTERNAL - TIDAK DIKIRIM KE MT5/BROKER."
    )


def update_paper_orders(candle):
    events = []

    high = candle["high"]
    low = candle["low"]

    for order in PAPER_ORDERS:
        if order["status"] == "PENDING":
            triggered = (
                order["side"] == "BUY"
                and high >= order["entry"]
            ) or (
                order["side"] == "SELL"
                and low <= order["entry"]
            )

            if triggered:
                order["status"] = "OPEN"
                order["activated_at"] = candle.get("time", "")

                events.append(
                    f"PENDING #{order['ticket']} AKTIF sebagai OPEN"
                )

                continue

        if order["status"] == "OPEN":
            hit_sl = (
                low <= order["sl"]
                if order["side"] == "BUY"
                else high >= order["sl"]
            )

            hit_tp = (
                high >= order["tp"]
                if order["side"] == "BUY"
                else low <= order["tp"]
            )

            if hit_sl and hit_tp:
                order["status"] = "REVIEW"
                events.append(
                    f"ORDER #{order['ticket']} REVIEW: "
                    "SL dan TP tersentuh bersamaan"
                )

            elif hit_sl:
                order["status"] = "CLOSED_SL"
                events.append(
                    f"ORDER #{order['ticket']} ditutup simulasi pada SL"
                )

            elif hit_tp:
                order["status"] = "CLOSED_TP"
                events.append(
                    f"ORDER #{order['ticket']} ditutup simulasi pada TP"
                )

    if events:
        save_safety_state()

    return events


def cancel_pending_orders(reason="Sinyal tidak lagi valid"):
    count = 0

    for order in PAPER_ORDERS:
        if order["status"] == "PENDING":
            order["status"] = "CANCELLED"
            order["cancel_reason"] = reason
            count += 1

    if count:
        save_safety_state()

    return count


def cancel_all():
    count = 0

    for order in PAPER_ORDERS:
        if order["status"] in ("OPEN", "PENDING"):
            order["status"] = "CANCELLED"
            order["cancel_reason"] = "Manual cancel all"
            count += 1

    if count:
        save_safety_state()

    return f"{count} ORDER DEMO DIBATALKAN."


def order_report():
    if not PAPER_ORDERS:
        return "BELUM ADA ORDER DEMO."

    lines = [
        f"MASTER CALL AI PRO {VERSION} - PAPER ORDER LIST"
    ]

    for order in PAPER_ORDERS[-15:]:
        lines.append(
            f"#{order['ticket']} | {order['type']} | "
            f"ENTRY {order['entry']:.2f} | "
            f"LOT {order['lot']} | {order['status']}"
        )

    return "\n".join(lines)


# =========================================================
# COMPLETE ANALYSIS
# =========================================================

def analyze():
    global LAST_PROCESSED_M5_CANDLE

    market = {}

    for name, interval in TIMEFRAMES.items():
        candles = get_candles(interval)

        market[name] = {
            "candles": candles,
            "trend": get_trend(candles)
        }

    trends = {
        name: market[name]["trend"]
        for name in TIMEFRAMES
    }

    h4 = trends["H4"]
    h1 = trends["H1"]
    m15 = trends["M15"]
    m5 = trends["M5"]
    m1 = trends["M1"]

    c5 = market["M5"]["candles"]
    c1 = market["M1"]["candles"]

    volatility = atr(c5)
    price = c5[-1]["close"]

    paper_events = []
    current_m5_time = c5[-1]["time"]

    if current_m5_time != LAST_PROCESSED_M5_CANDLE:
        paper_events = update_paper_orders(c5[-1])
        LAST_PROCESSED_M5_CANDLE = current_m5_time

        if not save_safety_state():
            logging.error("Gagal menyimpan M5 candle guard.")

    structure5 = get_structure(c5)
    structure1 = get_structure(c1)

    fvg = find_fvg(c5)
    liquidity = find_liquidity(c5)
    ob = find_order_block(c5)

    support, resistance, setup, retest = get_msnr(
        c5, volatility
    )

    direction = (
        h1 if h1 in ("BULLISH", "BEARISH") else "NONE"
    )

    opposite_h4 = (
        (direction == "BULLISH" and h4 == "BEARISH")
        or (direction == "BEARISH" and h4 == "BULLISH")
    )

    warning = "NO WARNING"

    if m15 == "BULLISH" and m5 == "BULLISH":
        warning = "PREPARE BUY"

    elif m15 == "BEARISH" and m5 == "BEARISH":
        warning = "PREPARE SELL"

    # RULE SCORE - BUKAN PROBABILITAS PROFIT
    score = 0

    if direction == "BULLISH":
        score += 15
        score += 10 if h4 == "BULLISH" else 5 if h4 == "SIDEWAYS" else 0
        score += 15 if m15 == "BULLISH" else 0
        score += 15 if m5 == "BULLISH" else 0
        score += 10 if m1 == "BULLISH" else 0

        score += 15 if (
            structure5["bos"] == "BULLISH"
            or structure1["bos"] == "BULLISH"
        ) else 0

        score += 10 if liquidity == "SELL-SIDE SWEPT" else 0

        score += 5 if (
            fvg
            and fvg["type"] == "BULLISH"
            and not fvg["mitigated"]
            and fvg["displacement"]
        ) else 0

        score += 5 if (
            ob
            and ob["type"] == "BULLISH"
            and not ob["mitigated"]
        ) else 0

    elif direction == "BEARISH":
        score += 15
        score += 10 if h4 == "BEARISH" else 5 if h4 == "SIDEWAYS" else 0
        score += 15 if m15 == "BEARISH" else 0
        score += 15 if m5 == "BEARISH" else 0
        score += 10 if m1 == "BEARISH" else 0

        score += 15 if (
            structure5["bos"] == "BEARISH"
            or structure1["bos"] == "BEARISH"
        ) else 0

        score += 10 if liquidity == "BUY-SIDE SWEPT" else 0

        score += 5 if (
            fvg
            and fvg["type"] == "BEARISH"
            and not fvg["mitigated"]
            and fvg["displacement"]
        ) else 0

        score += 5 if (
            ob
            and ob["type"] == "BEARISH"
            and not ob["mitigated"]
        ) else 0

    score += 5 if retest != "NONE" else 0
    score = min(score, 100)

    # FINAL SIGNAL
    signal = "NO TRADE"

    aligned = (
        direction != "NONE"
        and m15 == direction
        and m5 == direction
        and m1 in (direction, "SIDEWAYS")
        and not opposite_h4
    )

    structure_confirmed = (
        structure5["bos"] == direction
        or structure1["bos"] == direction
        or structure5["choch"] == direction
        or structure1["choch"] == direction
    )

    retest_confirmed = (
        (direction == "BULLISH" and retest == "BULLISH BREAKOUT + RETEST")
        or (direction == "BEARISH" and retest == "BEARISH BREAKOUT + RETEST")
    )

    sniper_m1_confirmed = candle_confirmation(c1, direction)
    sniper_m5_confirmed = candle_confirmation(c5, direction)

    sniper_candle_confirmed = (
        sniper_m1_confirmed and sniper_m5_confirmed
    )

    if (
        aligned
        and (structure_confirmed or retest_confirmed)
        and sniper_candle_confirmed
        and score >= MIN_CONFIDENCE
    ):
        signal = (
            "CONFIRMED BUY"
            if direction == "BULLISH"
            else "CONFIRMED SELL"
        )

    # INDICATIVE TRADE PLAN
    entry = price
    sl = tp1 = tp2 = tp3 = None

    if signal == "CONFIRMED BUY" and volatility > 0:
        sl = entry - volatility * 1.5
        tp1 = entry + volatility * 1.5
        tp2 = entry + volatility * 2.5
        tp3 = entry + volatility * 3.5

    elif signal == "CONFIRMED SELL" and volatility > 0:
        sl = entry + volatility * 1.5
        tp1 = entry - volatility * 1.5
        tp2 = entry - volatility * 2.5
        tp3 = entry - volatility * 3.5

    # PENDING PLAN
    pending_type = "NONE"
    pending_entry = None
    pending_sl = None
    pending_tp1 = None
    pending_tp2 = None
    pending_tp3 = None

    if direction == "BULLISH" and volatility > 0:
        pending_type = "BUY STOP"

        pending_entry = (
            max(c5[-1]["high"], c1[-1]["high"])
            + volatility * 0.10
        )

        pending_sl = pending_entry - volatility * 1.5
        pending_tp1 = pending_entry + volatility * 1.5
        pending_tp2 = pending_entry + volatility * 2.5
        pending_tp3 = pending_entry + volatility * 3.5

    elif direction == "BEARISH" and volatility > 0:
        pending_type = "SELL STOP"

        pending_entry = (
            min(c5[-1]["low"], c1[-1]["low"])
            - volatility * 0.10
        )

        pending_sl = pending_entry + volatility * 1.5
        pending_tp1 = pending_entry - volatility * 1.5
        pending_tp2 = pending_entry - volatility * 2.5
        pending_tp3 = pending_entry - volatility * 3.5

    # EARLY PLAN
    plan_entry = price
    plan_sl = plan_tp1 = plan_tp2 = plan_tp3 = None

    if direction == "BULLISH" and warning == "PREPARE BUY" and volatility > 0:
        plan_sl = plan_entry - volatility * 1.5
        plan_tp1 = plan_entry + volatility * 1.5
        plan_tp2 = plan_entry + volatility * 2.5
        plan_tp3 = plan_entry + volatility * 3.5

    elif direction == "BEARISH" and warning == "PREPARE SELL" and volatility > 0:
        plan_sl = plan_entry + volatility * 1.5
        plan_tp1 = plan_entry - volatility * 1.5
        plan_tp2 = plan_entry - volatility * 2.5
        plan_tp3 = plan_entry - volatility * 3.5

    def zone_text(zone):
        if not zone:
            return "NONE"

        status = "MITIGATED" if zone.get("mitigated") else "ACTIVE"

        return (
            f"{zone['type']} "
            f"{zone['low']:.2f}-{zone['high']:.2f} "
            f"[{status}]"
        )

    now = datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )

    report = f"""
🔥 MASTER CALL AI PRO {VERSION}

MARKET: {SYMBOL}
DATA: Twelve Data
UTC: {now}

INSTITUTIONAL
H4: {h4}
H1: {h1}
M15: {m15}

SNIPER
M5: {m5}
M1: {m1}

ICT / SMC
STRUCTURE M5: {structure5['structure']}
BOS M5: {structure5['bos']}
CHoCH M5: {structure5['choch']}
BOS M1: {structure1['bos']}
CHoCH M1: {structure1['choch']}
LIQUIDITY: {liquidity}

FVG M5: {zone_text(fvg)}
ORDER BLOCK M5: {zone_text(ob)}

MSNR
SUPPORT: {support:.2f}
RESISTANCE: {resistance:.2f}
SETUP: {setup}
BREAKOUT / RETEST: {retest}

PRICE: {price:.2f}
ATR M5: {volatility:.2f}

SNIPER CANDLE M1:
{"CONFIRMED" if sniper_m1_confirmed else "NOT_CONFIRMED"}

SNIPER CANDLE M5:
{"CONFIRMED" if sniper_m5_confirmed else "NOT_CONFIRMED"}

DUAL CONFIRMATION:
{"CONFIRMED" if sniper_candle_confirmed else "WAITING"}

EARLY WARNING: {warning}
FINAL SIGNAL: {signal}

RULE SCORE: {score}/100
MINIMUM SCORE: {MIN_CONFIDENCE}/100
"""

    if signal != "NO TRADE":
        report += f"""
SNIPER PLAN (INDIKATIF)
ENTRY: {entry:.2f}
SL: {sl:.2f}
TP1: {tp1:.2f}
TP2: {tp2:.2f}
TP3: {tp3:.2f}
"""

    if warning != "NO WARNING" and plan_sl is not None:
        report += f"""
EARLY PLAN (BUKAN SINYAL ENTRY)
ARAH: {direction}
REFERENSI ENTRY: {plan_entry:.2f}
SL: {plan_sl:.2f}
TP1: {plan_tp1:.2f}
TP2: {plan_tp2:.2f}
TP3: {plan_tp3:.2f}
TUNGGU FINAL SIGNAL.
"""

    if signal in ("CONFIRMED BUY", "CONFIRMED SELL") and pending_entry is not None:
        report += f"""
SNIPER PENDING PLAN (SIMULASI DEMO)
TYPE: {pending_type}
ENTRY: {pending_entry:.2f}
SL: {pending_sl:.2f}
TP1: {pending_tp1:.2f}
TP2: {pending_tp2:.2f}
TP3: {pending_tp3:.2f}
"""

    if paper_events:
        report += (
            "\nPAPER ORDER UPDATE:\n"
            + "\n".join(paper_events)
            + "\n"
        )

    report += f"""
MODE: DEMO / SIGNAL ONLY
VERSION: {VERSION}
Twelve Data bukan harga Bid/Ask broker Vantage.
Rule Score bukan probabilitas profit atau jaminan akurasi.
ICT/SMC/MSNR menggunakan deteksi heuristik.
MT5 Vantage: BELUM TERHUBUNG.
REAL EXECUTION: TERKUNCI.
MARKET ORDER: DINONAKTIFKAN.
AUTO DEFAULT: OFF.
"""

    return {
        "report": report,
        "warning": warning,
        "signal": signal,
        "price": price,
        "atr": volatility,
        "support": support,
        "resistance": resistance,
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "score": score,
        "paper_events": paper_events,
        "plan_entry": plan_entry,
        "plan_sl": plan_sl,
        "plan_tp1": plan_tp1,
        "plan_tp2": plan_tp2,
        "plan_tp3": plan_tp3,
        "pending_type": pending_type,
        "pending_entry": pending_entry,
        "pending_sl": pending_sl,
        "pending_tp1": pending_tp1,
        "pending_tp2": pending_tp2,
        "pending_tp3": pending_tp3,
        "sniper_m1_confirmed": sniper_m1_confirmed,
        "sniper_m5_confirmed": sniper_m5_confirmed,
        "m5_candle_time": current_m5_time
    }


# =========================================================
# COMMANDS
# =========================================================

def handle_message(message):
    global AUTO_TRADING
    global TRADING_MODE
    global LAST_AUTO_SIGNAL

    chat_id = str(message["chat"]["id"])
    CHAT_IDS.add(chat_id)

    command = message.get("text", "").strip()

    if not command:
        return

    if command == "/start":
        send_message(chat_id, f"""
🔥 MASTER CALL AI PRO {VERSION}

BOT: ONLINE
MARKET: {SYMBOL}
MODE: DEMO
AUTO: OFF
MT5: NOT CONNECTED
REAL EXECUTION: LOCKED

V4.8.1 FEATURES:
- HTTP 429 protection
- Candle cache M1-H4
- ICT / SMC / MSNR
- BOS / CHoCH
- FVG / Order Block
- Liquidity Sweep
- Dual Sniper Confirmation
- Risk Guard
- Persistent Safety State
- Anti-Duplicate M5 Signal
- M5 Candle Processing Protection

Semua order hanya simulasi DEMO.
""")

    elif command in ("/analisa", "📊 ANALISA"):
        try:
            result = analyze()
            send_message(chat_id, result["report"])

        except Exception as error:
            logging.exception("Analysis error")
            send_message(
                chat_id,
                "ANALYSIS ERROR:\n" + str(error)[:500]
            )

    elif command in ("/status", "📋 STATUS"):
        cache_status = []

        for interval, item in CANDLE_CACHE.items():
            age = time.monotonic() - item["time"]
            cache_status.append(f"{interval}: {age:.0f}s")

        send_message(chat_id, f"""
MASTER CALL AI PRO {VERSION}

BOT: ONLINE
MARKET: {SYMBOL}
MODE: {TRADING_MODE}
AUTO TRADING DEMO: {AUTO_TRADING}
MT5 CONNECTED: {MT5_CONNECTED}
ACTIVE PAPER ORDERS: {count_open_orders()}
TOTAL PAPER ORDERS: {len(PAPER_ORDERS)}
MAX LOT: {MAX_LOT}
REAL EXECUTION: LOCKED

RISK GUARD: ACTIVE
ANTI DUPLICATE: {"ACTIVE" if STATE_LOADED and STATE_HEALTHY else "LOCKED"}
M5 CANDLE GUARD: {"ACTIVE" if STATE_LOADED and STATE_HEALTHY else "LOCKED"}

PERSISTENT SAFETY: {"HEALTHY" if STATE_LOADED and STATE_HEALTHY else "ERROR/LOCKED"}
USED SIGNAL IDS: {len(USED_SIGNAL_IDS)}
WEBHOOK SECRET: {"CONFIGURED" if TRADINGVIEW_WEBHOOK_SECRET else "NOT CONFIGURED"}
WEBHOOK QUEUE: {WEBHOOK_QUEUE.qsize()}
LAST M5 CANDLE: {LAST_PROCESSED_M5_CANDLE or "NONE"}

CACHE:
{chr(10).join(cache_status) if cache_status else "BELUM ADA CACHE"}
""")

    elif command in ("🟢 DEMO MODE", "/demo"):
        TRADING_MODE = "DEMO"
        send_message(chat_id, "DEMO MODE AKTIF. Semua order simulasi.")

    elif command in ("🔴 REAL MODE", "/real"):
        send_message(
            chat_id,
            "REAL MODE TERKUNCI. MT5 belum terhubung dan tervalidasi."
        )

    elif command in ("🟢 AUTO ON", "🎯 SNIPER AUTO ON", "/auto_on"):
        if not STATE_LOADED:
            AUTO_TRADING = False
            send_message(
                chat_id,
                "AUTO DITOLAK: SAFETY STATE BELUM VALID."
            )
        elif TRADING_MODE != "DEMO":
            AUTO_TRADING = False
            send_message(chat_id, "AUTO hanya tersedia di DEMO.")
        else:
            AUTO_TRADING = True
            send_message(
                chat_id,
                "AUTO DEMO AKTIF. Pending hanya setelah FINAL SIGNAL dan Risk Guard lolos. Bukan order broker."
            )

    elif command in ("⛔ AUTO OFF", "/auto_off"):
        AUTO_TRADING = False
        LAST_AUTO_SIGNAL = None
        send_message(chat_id, "AUTO TRADING DEMO DIMATIKAN.")

    elif command in (
        "🟦 BUY MARKET", "/buy",
        "🟥 SELL MARKET", "/sell"
    ):
        send_message(
            chat_id,
            "ORDER MARKET DINONAKTIFKAN. Gunakan BUY STOP atau SELL STOP setelah FINAL SIGNAL terkonfirmasi."
        )

    elif command in (
        "🔵 BUY STOP", "/buystop",
        "🔴 SELL STOP", "/sellstop"
    ):
        try:
            result = analyze()

            if command in ("🔵 BUY STOP", "/buystop"):
                order = create_order("BUY", "BUY STOP", result)
            else:
                order = create_order("SELL", "SELL STOP", result)

            send_message(chat_id, order)

        except Exception as error:
            logging.exception("Pending order error")
            send_message(
                chat_id,
                "ORDER ERROR: " + str(error)[:400]
            )

    elif command in ("📂 OPEN ORDERS", "/orders"):
        send_message(chat_id, order_report())

    elif command in ("❌ CANCEL ALL", "/cancel"):
        send_message(chat_id, cancel_all())

    elif command in ("🛑 STOP ALL", "/stop"):
        AUTO_TRADING = False
        LAST_AUTO_SIGNAL = None

        send_message(
            chat_id,
            "STOP ALL AKTIF.\nAUTO OFF.\n" + cancel_all()
        )

    else:
        send_message(chat_id, "Perintah tidak dikenal. Ketik /start.")


# =========================================================
# TRADINGVIEW WEBHOOK - ALERT VALIDATION ONLY
# TradingView tidak dapat mengirim order ke broker melalui endpoint ini.
# =========================================================

class TradingViewHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logging.info("WEBHOOK %s", fmt % args)

    def _reply(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

        def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")

        if path != "/health":
            return self._reply(404, {
                "ok": False,
                "error": "not_found"
            })

        return self._reply(200, {
            "ok": True,
            "service": "MASTER CALL AI PRO",
            "version": VERSION,
            "webhook": (
                "enabled"
                if TRADINGVIEW_WEBHOOK_SECRET
                else "secret_not_configured"
            ),
            "execution": "signal_validation_only",
            "real_execution": "locked"
        })

    def do_POST(self):
        if self.path != "/tradingview":
            return self._reply(404, {"ok": False, "error": "not_found"})
        if not TRADINGVIEW_WEBHOOK_SECRET:
            return self._reply(503, {"ok": False, "error": "webhook_secret_not_configured"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8192:
                return self._reply(413, {"ok": False, "error": "invalid_body_size"})
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                return self._reply(400, {"ok": False, "error": "json_object_required"})
            supplied = str(payload.pop("secret", ""))
            if not hmac.compare_digest(supplied, TRADINGVIEW_WEBHOOK_SECRET):
                return self._reply(401, {"ok": False, "error": "unauthorized"})
            symbol = str(payload.get("symbol", "")).upper().replace(" ", "")
            if symbol not in ("XAUUSD", "XAU/USD", "OANDA:XAUUSD", "GOLD"):
                return self._reply(400, {"ok": False, "error": "symbol_not_supported"})
            action = str(payload.get("action", "")).upper().strip()
            if action not in ("BUY", "SELL", "NO TRADE"):
                return self._reply(400, {"ok": False, "error": "invalid_action"})
            alert_id = str(payload.get("id", "")).strip()
            if not alert_id or len(alert_id) > 120:
                return self._reply(400, {"ok": False, "error": "valid_id_required"})
            with WEBHOOK_LOCK:
                if alert_id in WEBHOOK_SEEN_IDS:
                    return self._reply(200, {"ok": True, "status": "duplicate_ignored"})
                if WEBHOOK_QUEUE.full():
                    return self._reply(429, {"ok": False, "error": "queue_full"})
                WEBHOOK_SEEN_IDS.add(alert_id)
                if len(WEBHOOK_SEEN_IDS) > 3000:
                    WEBHOOK_SEEN_IDS.clear()
                    WEBHOOK_SEEN_IDS.add(alert_id)
                WEBHOOK_QUEUE.put_nowait({
                    "id": alert_id,
                    "symbol": symbol,
                    "action": action,
                    "timeframe": str(payload.get("timeframe", "unknown"))[:20],
                    "received_at": datetime.now(timezone.utc).isoformat()
                })
            return self._reply(202, {"ok": True, "status": "queued_for_ai_validation"})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return self._reply(400, {"ok": False, "error": "invalid_json"})
        except Exception:
            logging.exception("TradingView webhook handler error")
            return self._reply(500, {"ok": False, "error": "internal_error"})


def start_webhook_server():
    try:
        server = ThreadingHTTPServer((WEBHOOK_HOST, WEBHOOK_PORT), TradingViewHandler)
        logging.info("TradingView webhook listening on %s:%s", WEBHOOK_HOST, WEBHOOK_PORT)
        server.serve_forever()
    except Exception:
        logging.exception("TradingView webhook server failed to start")


def validate_tradingview_queue(result):
    """Cocokkan alert TradingView dengan hasil analisis internal terbaru."""
    while True:
        try:
            alert = WEBHOOK_QUEUE.get_nowait()
        except queue.Empty:
            break
        action = alert["action"]
        expected = (
            "CONFIRMED BUY" if action == "BUY" else
            "CONFIRMED SELL" if action == "SELL" else "NO TRADE"
        )
        accepted = result.get("signal") == expected
        verdict = "VALIDATED" if accepted else "REJECTED / MISMATCH"
        note = (
            f"TRADINGVIEW {verdict}\n"
            f"ID: {alert['id']}\n"
            f"ACTION: {action}\n"
            f"TIMEFRAME: {alert['timeframe']}\n"
            f"AI FINAL SIGNAL: {result.get('signal')}\n"
            f"RULE SCORE: {result.get('score')}/100\n"
            "Tidak ada order broker yang dikirim."
        )
        for chat_id in list(CHAT_IDS):
            try:
                send_message(chat_id, note)
            except Exception:
                logging.exception("Gagal mengirim hasil validasi TradingView")
        WEBHOOK_QUEUE.task_done()


# =========================================================
# MAIN LOOP
# =========================================================

def main():
    global LAST_UPDATE_ID
    global LAST_AUTO_SIGNAL

    load_safety_state()

    logging.info(
        "MASTER CALL AI PRO %s STARTED | STATE_LOADED=%s",
        VERSION,
        STATE_LOADED
    )

    telegram(
        "deleteWebhook",
        {"drop_pending_updates": "false"}
    )

    telegram("getMe")

    next_auto = time.time() + AUTO_INTERVAL

    while True:
        try:
            updates = telegram(
                "getUpdates",
                {
                    "offset": LAST_UPDATE_ID + 1,
                    "timeout": 20
                }
            )

            for update in updates.get("result", []):
                LAST_UPDATE_ID = update["update_id"]

                if "message" in update:
                    handle_message(update["message"])

            if time.time() >= next_auto:
                if CHAT_IDS:
                    try:
                        result = analyze()
                        validate_tradingview_queue(result)

                        state = (
                            result["warning"]
                            + "|"
                            + result["signal"]
                        )

                        if state != LAST_ALERT.get("state"):
                            for chat_id in list(CHAT_IDS):
                                send_message(
                                    chat_id,
                                    result["report"]
                                )

                            LAST_ALERT["state"] = state

                        signal = result["signal"]

                        active_pending_side = next(
                            (
                                order["side"]
                                for order in PAPER_ORDERS
                                if order["status"] == "PENDING"
                            ),
                            None
                        )

                        valid_side = (
                            "BUY"
                            if signal == "CONFIRMED BUY"
                            else "SELL"
                            if signal == "CONFIRMED SELL"
                            else None
                        )

                        if (
                            active_pending_side
                            and valid_side != active_pending_side
                        ):
                            cancelled = cancel_pending_orders(
                                "Final signal hilang atau berbalik"
                            )

                            if cancelled:
                                for chat_id in list(CHAT_IDS):
                                    send_message(
                                        chat_id,
                                        f"{VERSION} SAFETY: "
                                        f"{cancelled} pending DEMO "
                                        "dibatalkan kerana sinyal berubah."
                                    )

                            LAST_AUTO_SIGNAL = None

                        if (
                            AUTO_TRADING
                            and TRADING_MODE == "DEMO"
                            and STATE_LOADED
            and STATE_HEALTHY
                            and signal in (
                                "CONFIRMED BUY",
                                "CONFIRMED SELL"
                            )
                        ):
                            order_message = create_sniper_pending(result)

                            for chat_id in list(CHAT_IDS):
                                send_message(
                                    chat_id,
                                    "AUTO DEMO PAPER ORDER:\n"
                                    + order_message
                                )

                            LAST_AUTO_SIGNAL = signal

                        if signal == "NO TRADE":
                            LAST_AUTO_SIGNAL = None

                    except Exception:
                        logging.exception("Auto analysis error")

                next_auto = time.time() + AUTO_INTERVAL

        except Exception:
            logging.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    threading.Thread(target=start_webhook_server, daemon=True).start()
    main()
