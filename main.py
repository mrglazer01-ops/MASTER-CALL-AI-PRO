import os
import time
import json
import logging
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

# =========================================================
# MASTER CALL AI PRO V4.5
# API CACHE + HTTP 429 PROTECTION
# DEMO ONLY - REAL EXECUTION LOCKED
# =========================================================

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
API_KEY = os.getenv("TWELVE_DATA_API_KEY")
SYMBOL = os.getenv("TWELVE_DATA_SYMBOL", "XAU/USD")

AUTO_INTERVAL = max(300, int(os.getenv("AUTO_INTERVAL_SECONDS", "300")))
MIN_CONFIDENCE = max(50, min(100, int(os.getenv("MIN_CONFIDENCE", "75"))))

TIMEFRAMES = {
    "H4": "4h",
    "H1": "1h",
    "M15": "15min",
    "M5": "5min",
    "M1": "1min",
}

# Cache candle dalam detik
CACHE_TTL = {
    "1min": 60,
    "5min": 60,
    "15min": 60,
    "1h": 300,
    "4h": 900,
}

CANDLE_CACHE = {}
API_RETRY_DELAYS = [2, 4, 8]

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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


class RateLimitError(Exception):
    pass


if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur di Environment Variables.")

if not API_KEY:
    raise RuntimeError("TWELVE_DATA_API_KEY belum diatur di Environment Variables.")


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
                ["🟦 BUY MARKET", "🟥 SELL MARKET"],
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
        headers={"User-Agent": "MasterCallAIPro/4.5"}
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
            except ValueError:
                delay = API_RETRY_DELAYS[attempt]

            logging.warning(
                "HTTP 429. Percobaan %s, tunggu %s detik.",
                attempt + 1,
                delay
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

    # Gunakan cache selama masih berlaku
    if cached:
        age = now - cached["time"]
        ttl = CACHE_TTL.get(interval, 60)

        if age < ttl:
            logging.info(
                "CACHE HIT %s | %.1f detik",
                interval,
                age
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
# ICT / SMC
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

    prev_high, last_high = highs[-2][1], highs[-1][1]
    prev_low, last_low = lows[-2][1], lows[-1][1]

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


def find_fvg(candles):

    start = max(2, len(candles) - 25)

    for i in range(len(candles) - 1, start - 1, -1):

        first = candles[i - 2]
        third = candles[i]

        if first["high"] < third["low"]:
            return {
                "type": "BULLISH",
                "low": first["high"],
                "high": third["low"]
            }

        if first["low"] > third["high"]:
            return {
                "type": "BEARISH",
                "low": third["high"],
                "high": first["low"]
            }

    return None


def find_liquidity(candles):

    recent = candles[-21:-1]
    last = candles[-1]

    if not recent:
        return "NONE"

    prior_high = max(c["high"] for c in recent)
    prior_low = min(c["low"] for c in recent)

    if last["high"] > prior_high and last["close"] < prior_high:
        return "BUY-SIDE SWEPT"

    if last["low"] < prior_low and last["close"] > prior_low:
        return "SELL-SIDE SWEPT"

    return "NONE"


def find_order_block(candles):

    recent = candles[-20:]

    for i in range(len(recent) - 2, 0, -1):

        current = recent[i]
        following = recent[i + 1]

        if (
            current["close"] < current["open"]
            and following["close"] > current["high"]
        ):
            return {
                "type": "BULLISH",
                "low": current["low"],
                "high": current["high"]
            }

        if (
            current["close"] > current["open"]
            and following["close"] < current["low"]
        ):
            return {
                "type": "BEARISH",
                "low": current["low"],
                "high": current["high"]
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

    elif last["low"] < previous["low"] and last["close"] > previous["low"]:
        setup = "BULLISH REJECTION"

    elif last["high"] > previous["high"] and last["close"] < previous["high"]:
        setup = "BEARISH REJECTION"

    recent = candles[-4:]
    breakout_retest = "NONE"

    if len(recent) >= 3:

        before, breakout, retest = recent[-3], recent[-2], recent[-1]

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
# DEMO ORDER ENGINE
# =========================================================

def count_open_orders():

    return sum(
        1 for order in PAPER_ORDERS
        if order["status"] in ("OPEN", "PENDING")
    )


def create_order(side, order_type, result):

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

    if count_open_orders() >= MAX_OPEN_POSITIONS:
        return "Batas order aktif DEMO tercapai."

    keys = (
        "pending_entry",
        "pending_sl",
        "pending_tp1",
        "pending_tp2",
        "pending_tp3"
    )

    if any(result.get(key) is None for key in keys):
        return "ORDER DITOLAK: Entry/SL/TP belum lengkap."

    entry = result["pending_entry"]
    sl = result["pending_sl"]
    tp = result["pending_tp2"]

    if side == "BUY" and not (sl < entry < tp):
        return "ORDER DITOLAK: Struktur harga BUY tidak valid."

    if side == "SELL" and not (tp < entry < sl):
        return "ORDER DITOLAK: Struktur harga SELL tidak valid."

    return create_sniper_pending(result)


def create_sniper_pending(result):

    global NEXT_TICKET

    if TRADING_MODE != "DEMO":
        return "REAL MODE TERKUNCI."

    if result["signal"] not in (
        "CONFIRMED BUY",
        "CONFIRMED SELL"
    ):
        return "TIDAK ADA FINAL SIGNAL. Pending tidak dibuat."

    if count_open_orders() >= MAX_OPEN_POSITIONS:
        return "Batas order aktif DEMO tercapai."

    required = (
        "pending_entry",
        "pending_sl",
        "pending_tp1",
        "pending_tp2",
        "pending_tp3"
    )

    if any(result.get(key) is None for key in required):
        return "Entry/SL/TP tidak lengkap."

    side = (
        "BUY"
        if result["signal"] == "CONFIRMED BUY"
        else "SELL"
    )

    entry = result["pending_entry"]
    sl = result["pending_sl"]
    tp = result["pending_tp2"]

    if side == "BUY" and not (sl < entry < tp):
        return "Level BUY tidak valid."

    if side == "SELL" and not (tp < entry < sl):
        return "Level SELL tidak valid."

    order_type = side + " STOP"

    order = {
        "ticket": NEXT_TICKET,
        "side": side,
        "type": order_type,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "lot": MAX_LOT,
        "status": "PENDING"
    }

    PAPER_ORDERS.append(order)
    NEXT_TICKET += 1

    return (
        "SNIPER PENDING DEMO DIBUAT\n"
        f"TICKET: {order['ticket']}\n"
        f"TYPE: {order_type}\n"
        f"LOT: {MAX_LOT}\n"
        f"ENTRY: {entry:.2f}\n"
        f"SL: {sl:.2f}\n"
        f"TP: {tp:.2f} (TP2)\n"
        "STATUS: PENDING\n\n"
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
                    f"ORDER #{order['ticket']} REVIEW: SL dan TP tersentuh bersamaan"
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

    return events


def cancel_pending_orders(reason="Sinyal tidak lagi valid"):

    count = 0

    for order in PAPER_ORDERS:

        if order["status"] == "PENDING":
            order["status"] = "CANCELLED"
            order["cancel_reason"] = reason
            count += 1

    return count


def cancel_all():

    count = 0

    for order in PAPER_ORDERS:

        if order["status"] in ("OPEN", "PENDING"):
            order["status"] = "CANCELLED"
            count += 1

    return f"{count} ORDER DEMO DIBATALKAN."


def order_report():

    if not PAPER_ORDERS:
        return "BELUM ADA ORDER DEMO."

    lines = ["MASTER CALL AI PRO V4.5 - PAPER ORDER LIST"]

    for order in PAPER_ORDERS[-15:]:

        lines.append(
            f"#{order['ticket']} | {order['type']} | "
            f"ENTRY {order['entry']:.2f} | LOT {order['lot']} | "
            f"{order['status']}"
        )

    return "\n".join(lines)


# =========================================================
# COMPLETE ANALYSIS
# =========================================================

def analyze():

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

    paper_events = update_paper_orders(c5[-1])

    structure5 = get_structure(c5)
    structure1 = get_structure(c1)

    fvg = find_fvg(c5)
    liquidity = find_liquidity(c5)
    ob = find_order_block(c5)

    support, resistance, setup, retest = get_msnr(
        c5,
        volatility
    )

    direction = (
        h1
        if h1 in ("BULLISH", "BEARISH")
        else "NONE"
    )

    opposite_h4 = (
        (direction == "BULLISH" and h4 == "BEARISH")
        or
        (direction == "BEARISH" and h4 == "BULLISH")
    )

    warning = "NO WARNING"

    if m15 == "BULLISH" and m5 == "BULLISH":
        warning = "PREPARE BUY"

    elif m15 == "BEARISH" and m5 == "BEARISH":
        warning = "PREPARE SELL"

    # RULE SCORE - bukan probabilitas profit
    score = 0

    if direction == "BULLISH":

        score += 15
        score += 10 if h4 == "BULLISH" else (
            5 if h4 == "SIDEWAYS" else 0
        )

        score += 15 if m15 == "BULLISH" else 0
        score += 15 if m5 == "BULLISH" else 0
        score += 10 if m1 == "BULLISH" else 0

        score += 15 if (
            structure5["bos"] == "BULLISH"
            or structure1["bos"] == "BULLISH"
        ) else 0

        score += 10 if liquidity == "SELL-SIDE SWEPT" else 0
        score += 5 if fvg and fvg["type"] == "BULLISH" else 0
        score += 5 if ob and ob["type"] == "BULLISH" else 0

    elif direction == "BEARISH":

        score += 15
        score += 10 if h4 == "BEARISH" else (
            5 if h4 == "SIDEWAYS" else 0
        )

        score += 15 if m15 == "BEARISH" else 0
        score += 15 if m5 == "BEARISH" else 0
        score += 10 if m1 == "BEARISH" else 0

        score += 15 if (
            structure5["bos"] == "BEARISH"
            or structure1["bos"] == "BEARISH"
        ) else 0

        score += 10 if liquidity == "BUY-SIDE SWEPT" else 0
        score += 5 if fvg and fvg["type"] == "BEARISH" else 0
        score += 5 if ob and ob["type"] == "BEARISH" else 0

    score += 5 if retest != "NONE" else 0
    score = min(score, 100)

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
        (direction == "BULLISH"
         and retest == "BULLISH BREAKOUT + RETEST")
        or
        (direction == "BEARISH"
         and retest == "BEARISH BREAKOUT + RETEST")
    )

    sniper_m1_confirmed = candle_confirmation(c1, direction)
    sniper_m5_confirmed = candle_confirmation(c5, direction)

    sniper_candle_confirmed = (
        sniper_m1_confirmed or sniper_m5_confirmed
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

    plan_entry = price

    plan_sl = None
    plan_tp1 = None
    plan_tp2 = None
    plan_tp3 = None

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

        return (
            f"{zone['type']} "
            f"{zone['low']:.2f}-{zone['high']:.2f}"
        )

    now = datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )

    report = f"""
🔥 MASTER CALL AI PRO V4.5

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

SNIPER CANDLE M1: {"CONFIRMED" if sniper_m1_confirmed else "NOT_CONFIRMED"}
SNIPER CANDLE M5: {"CONFIRMED" if sniper_m5_confirmed else "NOT_CONFIRMED"}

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

    report += """
MODE: DEMO / SIGNAL ONLY
Twelve Data bukan harga Bid/Ask broker Vantage.
Rule Score bukan probabilitas profit atau jaminan akurasi.
ICT/SMC/MSNR menggunakan deteksi heuristik.
MT5 Vantage: BELUM TERHUBUNG.
REAL EXECUTION: TERKUNCI.
MARKET ORDER: DINONAKTIFKAN.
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
        "sniper_m5_confirmed": sniper_m5_confirmed
    }


# =========================================================
# COMMANDS
# =========================================================

def handle_message(message):

    global AUTO_TRADING, TRADING_MODE

    chat_id = str(message["chat"]["id"])
    CHAT_IDS.add(chat_id)

    command = message.get("text", "").strip()

    if not command:
        return

    if command == "/start":

        send_message(chat_id, """
🔥 MASTER CALL AI PRO V4.5

BOT: ONLINE
MARKET: XAUUSD
MODE: DEMO
AUTO: OFF
MT5: NOT CONNECTED
REAL EXECUTION: LOCKED

V4.5 FEATURES:
- HTTP 429 protection
- Automatic retry
- Candle cache M1-H4
- ICT / SMC
- MSNR
- Sniper analysis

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

            cache_status.append(
                f"{interval}: {age:.0f}s"
            )

        send_message(chat_id, f"""
MASTER CALL AI PRO V4.5

BOT: ONLINE
MARKET: {SYMBOL}
MODE: {TRADING_MODE}
AUTO TRADING DEMO: {AUTO_TRADING}
MT5 CONNECTED: {MT5_CONNECTED}
ACTIVE PAPER ORDERS: {count_open_orders()}
MAX LOT: {MAX_LOT}
REAL EXECUTION: LOCKED

CACHE:
{chr(10).join(cache_status) if cache_status else "BELUM ADA CACHE"}
""")

    elif command in ("🟢 DEMO MODE", "/demo"):

        TRADING_MODE = "DEMO"

        send_message(
            chat_id,
            "DEMO MODE AKTIF. Semua order simulasi."
        )

    elif command in ("🔴 REAL MODE", "/real"):

        send_message(
            chat_id,
            "REAL MODE TERKUNCI. MT5 belum terhubung dan tervalidasi."
        )

    elif command in ("🟢 AUTO ON", "🎯 SNIPER AUTO ON", "/auto_on"):

        AUTO_TRADING = True

        send_message(
            chat_id,
            "AUTO DEMO AKTIF. Pending hanya setelah FINAL SIGNAL terkonfirmasi. Bukan order broker."
        )

    elif command in ("⛔ AUTO OFF", "/auto_off"):

        AUTO_TRADING = False

        send_message(
            chat_id,
            "AUTO TRADING DEMO DIMATIKAN."
        )

    # MARKET ORDER TIDAK BOLEH MEMANGGIL ANALISA
    elif command in (
        "🟦 BUY MARKET", "/buy",
        "🟥 SELL MARKET", "/sell"
    ):

        send_message(
            chat_id,
            "ORDER MARKET DINONAKTIFKAN. "
            "Gunakan BUY STOP atau SELL STOP setelah FINAL SIGNAL terkonfirmasi."
        )

    elif command in (
        "🔵 BUY STOP", "/buystop",
        "🔴 SELL STOP", "/sellstop"
    ):

        try:

            result = analyze()

            if command in ("🔵 BUY STOP", "/buystop"):

                order = create_order(
                    "BUY",
                    "BUY STOP",
                    result
                )

            else:

                order = create_order(
                    "SELL",
                    "SELL STOP",
                    result
                )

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

        send_message(
            chat_id,
            "STOP ALL AKTIF.\nAUTO OFF.\n" + cancel_all()
        )

    else:

        send_message(
            chat_id,
            "Perintah tidak dikenal. Ketik /start."
        )


# =========================================================
# MAIN LOOP
# =========================================================

def main():

    global LAST_UPDATE_ID
    global LAST_AUTO_SIGNAL

    logging.info("MASTER CALL AI PRO V4.5 STARTED")

    telegram("deleteWebhook", {
        "drop_pending_updates": "false"
    })

    telegram("getMe")

    next_auto = time.time() + AUTO_INTERVAL

    while True:

        try:

            updates = telegram("getUpdates", {
                "offset": LAST_UPDATE_ID + 1,
                "timeout": 20
            })

            for update in updates.get("result", []):

                LAST_UPDATE_ID = update["update_id"]

                if "message" in update:
                    handle_message(update["message"])

            if time.time() >= next_auto:

                if CHAT_IDS:

                    try:

                        result = analyze()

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
                            else
                            "SELL"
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
                                        f"V4.5 SAFETY: {cancelled} pending DEMO dibatalkan kerana sinyal berubah."
                                    )

                            LAST_AUTO_SIGNAL = None

                        if (
                            AUTO_TRADING
                            and TRADING_MODE == "DEMO"
                            and signal in (
                                "CONFIRMED BUY",
                                "CONFIRMED SELL"
                            )
                            and signal != LAST_AUTO_SIGNAL
                        ):

                            order_message = create_sniper_pending(
                                result
                            )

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

                        logging.exception(
                            "Auto analysis error"
                        )

                next_auto = time.time() + AUTO_INTERVAL

        except Exception:

            logging.exception("Main loop error")

            time.sleep(5)


if __name__ == "__main__":
    main()
