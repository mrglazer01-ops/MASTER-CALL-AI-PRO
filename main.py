import os
import time
import json
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# ==========================================
# MASTER CALL AI PRO V3.2
# INSTITUTIONAL + SNIPER + EARLY WARNING
# ==========================================

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
API_KEY = os.getenv("TWELVE_DATA_API_KEY")
SYMBOL = os.getenv("TWELVE_DATA_SYMBOL", "XAU/USD")

AUTO_INTERVAL = max(300, int(os.getenv("AUTO_INTERVAL_SECONDS", "300")))
MIN_CONFIDENCE = int(os.getenv("MIN_CONFIDENCE", "75"))

TIMEFRAMES = {
    "H4": "4h",
    "H1": "1h",
    "M15": "15min",
    "M5": "5min",
    "M1": "1min"
}

CHAT_IDS = set()
AUTO_ENABLED = True
LAST_UPDATE_ID = 0
LAST_ALERT = {}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur")

if not API_KEY:
    raise RuntimeError("TWELVE_DATA_API_KEY belum diatur")


# ==========================================
# HTTP
# ==========================================

def request_json(url, params=None, timeout=25):
    if params:
        url += "?" + urllib.parse.urlencode(params)

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MasterCallAIPro/3.2"}
    )

    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode())


def telegram(method, data=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    body = urllib.parse.urlencode(data or {}).encode()

    req = urllib.request.Request(url, data=body)

    with urllib.request.urlopen(req, timeout=25) as response:
        result = json.loads(response.read().decode())

    if not result.get("ok"):
        raise RuntimeError(str(result))

    return result


def send_message(chat_id, message):
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": message
    })


# ==========================================
# CANDLE DATA
# ==========================================

def get_candles(interval):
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
            data.get("message", "Data candle tidak tersedia")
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
        raise RuntimeError("Candle kurang dari 60")

    # Abaikan candle terakhir yang mungkin belum selesai.
    return candles[:-1]


# ==========================================
# INDICATORS
# ==========================================

def sma(values, period):
    return sum(values[-period:]) / period


def atr(candles, period=14):
    values = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous = candles[i - 1]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"])
        )

        values.append(tr)

    return sum(values[-period:]) / min(period, len(values))


def get_trend(candles):
    closes = [c["close"] for c in candles]

    fast = sma(closes, 20)
    slow = sma(closes, 50)
    price = closes[-1]

    if fast > slow and price > fast:
        return "BULLISH"

    if fast < slow and price < fast:
        return "BEARISH"

    return "SIDEWAYS"


# ==========================================
# SWING STRUCTURE
# ==========================================

def get_pivots(candles, window=2):
    highs = []
    lows = []

    for i in range(window, len(candles) - window):
        high = candles[i]["high"]
        low = candles[i]["low"]

        if all(
            high > candles[j]["high"]
            for j in range(i-window, i+window+1)
            if j != i
        ):
            highs.append((i, high))

        if all(
            low < candles[j]["low"]
            for j in range(i-window, i+window+1)
            if j != i
        ):
            lows.append((i, low))

    return highs, lows


def get_structure(candles):
    highs, lows = get_pivots(candles)

    result = {
        "structure": "UNKNOWN",
        "bos": "NONE",
        "choch": "NONE",
        "high": None,
        "low": None
    }

    if len(highs) < 2 or len(lows) < 2:
        return result

    previous_high = highs[-2][1]
    last_high = highs[-1][1]

    previous_low = lows[-2][1]
    last_low = lows[-1][1]

    close = candles[-1]["close"]

    if last_high > previous_high and last_low > previous_low:
        result["structure"] = "HH / HL"

    elif last_high < previous_high and last_low < previous_low:
        result["structure"] = "LH / LL"

    result["high"] = last_high
    result["low"] = last_low

    if close > last_high:
        result["bos"] = "BULLISH"

    elif close < last_low:
        result["bos"] = "BEARISH"

    return result


# ==========================================
# FVG
# ==========================================

def find_fvg(candles):
    for i in range(len(candles)-1, max(1, len(candles)-20), -1):
        first = candles[i-2]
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


# ==========================================
# LIQUIDITY SWEEP
# ==========================================

def find_liquidity(candles):
    recent = candles[-21:-1]
    last = candles[-1]

    previous_high = max(c["high"] for c in recent)
    previous_low = min(c["low"] for c in recent)

    if last["high"] > previous_high and last["close"] < previous_high:
        return "BUY-SIDE SWEPT"

    if last["low"] < previous_low and last["close"] > previous_low:
        return "SELL-SIDE SWEPT"

    return "NONE"


# ==========================================
# ORDER BLOCK
# ==========================================

def find_order_block(candles):
    recent = candles[-15:]

    for i in range(len(recent)-2, 0, -1):
        current = recent[i]
        following = recent[i+1]

        if (
            current["close"] < current["open"]
            and following["close"] > current["high"]
        ):
            return (
                "BULLISH",
                current["low"],
                current["high"]
            )

        if (
            current["close"] > current["open"]
            and following["close"] < current["low"]
        ):
            return (
                "BEARISH",
                current["low"],
                current["high"]
            )

    return None


# ==========================================
# MSNR
# ==========================================

def get_msnr(candles):
    highs, lows = get_pivots(candles)

    support = min(
        [x[1] for x in lows[-5:]]
    ) if lows else candles[-1]["low"]

    resistance = max(
        [x[1] for x in highs[-5:]]
    ) if highs else candles[-1]["high"]

    last = candles[-1]
    previous = candles[-2]

    setup = "NONE"

    if last["close"] > resistance:
        setup = "BULLISH BREAKOUT"

    elif last["close"] < support:
        setup = "BEARISH BREAKOUT"

    elif last["low"] < previous["low"] and last["close"] > previous["low"]:
        setup = "BULLISH REJECTION"

    elif last["high"] > previous["high"] and last["close"] < previous["high"]:
        setup = "BEARISH REJECTION"

    return support, resistance, setup


# ==========================================
# COMPLETE ANALYSIS
# ==========================================

def analyze():
    market = {}

    for name, interval in TIMEFRAMES.items():
        candles = get_candles(interval)

        market[name] = {
            "candles": candles,
            "trend": get_trend(candles)
        }

    h4 = market["H4"]["trend"]
    h1 = market["H1"]["trend"]
    m15 = market["M15"]["trend"]
    m5 = market["M5"]["trend"]
    m1 = market["M1"]["trend"]

    c5 = market["M5"]["candles"]
    c1 = market["M1"]["candles"]

    structure5 = get_structure(c5)
    structure1 = get_structure(c1)

    fvg = find_fvg(c5)
    liquidity = find_liquidity(c5)
    ob = find_order_block(c5)

    support, resistance, setup = get_msnr(c5)

    price = c5[-1]["close"]
    volatility = atr(c5)

    institutional = "NONE"

    if h4 == "BULLISH" and h1 == "BULLISH":
        institutional = "BUY"

    elif h4 == "BEARISH" and h1 == "BEARISH":
        institutional = "SELL"

    score = 0

    if institutional == "BUY":
        score += 25 if m15 == "BULLISH" else 0
        score += 20 if m5 == "BULLISH" else 0
        score += 15 if m1 == "BULLISH" else 0

    elif institutional == "SELL":
        score += 25 if m15 == "BEARISH" else 0
        score += 20 if m5 == "BEARISH" else 0
        score += 15 if m1 == "BEARISH" else 0

    if liquidity != "NONE":
        score += 10

    if fvg and institutional == fvg["type"]:
        score += 10

    if ob and institutional == ob[0]:
        score += 10

    if setup != "NONE":
        score += 10

    score = min(score, 100)

    warning = "NO WARNING"
    signal = "NO TRADE"

    # EARLY WARNING
    if institutional == "BUY" and m15 == "BULLISH":
        warning = "PREPARE BUY"

    elif institutional == "SELL" and m15 == "BEARISH":
        warning = "PREPARE SELL"

    # SNIPER CONFIRMATION
    if (
        institutional == "BUY"
        and m15 == "BULLISH"
        and m5 == "BULLISH"
        and m1 == "BULLISH"
        and structure1["bos"] == "BULLISH"
        and score >= MIN_CONFIDENCE
    ):
        signal = "CONFIRMED BUY"

    elif (
        institutional == "SELL"
        and m15 == "BEARISH"
        and m5 == "BEARISH"
        and m1 == "BEARISH"
        and structure1["bos"] == "BEARISH"
        and score >= MIN_CONFIDENCE
    ):
        signal = "CONFIRMED SELL"

    entry = price
    sl = tp1 = tp2 = tp3 = None

    if signal == "CONFIRMED BUY":
        sl = entry - volatility * 1.5
        tp1 = entry + volatility * 1.5
        tp2 = entry + volatility * 2.5
        tp3 = entry + volatility * 3.5

    elif signal == "CONFIRMED SELL":
        sl = entry + volatility * 1.5
        tp1 = entry - volatility * 1.5
        tp2 = entry - volatility * 2.5
        tp3 = entry - volatility * 3.5

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    fvg_text = "NONE"

    if fvg:
        fvg_text = (
            f"{fvg['type']} FVG "
            f"{fvg['low']:.2f}-{fvg['high']:.2f}"
        )

    ob_text = "NONE"

    if ob:
        ob_text = (
            f"{ob[0]} OB "
            f"{ob[1]:.2f}-{ob[2]:.2f}"
        )

    report = f"""
🔥 MASTER CALL AI PRO V3.2
INSTITUTIONAL + SNIPER

MARKET: {SYMBOL}
DATA UTC: {now}

INSTITUTIONAL ENGINE
H4: {h4}
H1: {h1}
M15: {m15}

SNIPER ENGINE
M5: {m5}
M1: {m1}

ICT / SMC
STRUCTURE: {structure5['structure']}
BOS M5: {structure5['bos']}
BOS M1: {structure1['bos']}
LIQUIDITY: {liquidity}

FVG: {fvg_text}
ORDER BLOCK: {ob_text}

MSNR
SUPPORT: {support:.2f}
RESISTANCE: {resistance:.2f}
SETUP: {setup}

PRICE: {price:.2f}

EARLY WARNING: {warning}
FINAL SIGNAL: {signal}
RULE SCORE: {score}/100
"""

    if signal in ("CONFIRMED BUY", "CONFIRMED SELL"):
        report += f"""
ENTRY: {entry:.2f}
STOP LOSS: {sl:.2f}
TP1: {tp1:.2f}
TP2: {tp2:.2f}
TP3: {tp3:.2f}
"""

    elif warning != "NO WARNING":
        report += "\nALASAN: Menunggu konfirmasi sniper M1.\n"

    else:
        report += "\nALASAN: Setup belum memenuhi syarat.\n"

    report += """
MODE: SIGNAL ONLY / DEMO
Twelve Data bukan harga Bid/Ask broker.
Rule Score bukan probabilitas profit.
Tidak ada eksekusi order MT5.
"""

    return report, warning, signal, price


# ==========================================
# TELEGRAM COMMANDS
# ==========================================

def handle_message(message):
    global AUTO_ENABLED

    chat_id = str(message["chat"]["id"])
    command = message.get("text", "").strip().split()[0].lower()

    if command == "/start":
        CHAT_IDS.add(chat_id)

        send_message(chat_id, """
🔥 MASTER CALL AI PRO V3.2

BOT ONLINE

ICT + SMC + MSNR
INSTITUTIONAL + SNIPER

Perintah:
/start
/status
/analisa
/auto_on
/auto_off
""")

    elif command == "/status":
        send_message(chat_id, f"""
MASTER CALL AI PRO V3.2
STATUS: ONLINE
MARKET: {SYMBOL}
AUTO: {AUTO_ENABLED}
INTERVAL: {AUTO_INTERVAL} DETIK
MODE: SIGNAL ONLY / DEMO
""")

    elif command == "/analisa":
        try:
            report, warning, signal, price = analyze()
            send_message(chat_id, report)

        except Exception as error:
            logging.exception("Analysis error")
            send_message(
                chat_id,
                "ANALYSIS ERROR:\n" + str(error)[:800]
            )

    elif command == "/auto_on":
        CHAT_IDS.add(chat_id)
        AUTO_ENABLED = True
        send_message(chat_id, "AUTO ANALYSIS AKTIF.")

    elif command == "/auto_off":
        AUTO_ENABLED = False
        send_message(chat_id, "AUTO ANALYSIS DIMATIKAN.")

    else:
        send_message(chat_id, "Perintah tidak dikenal. Ketik /start.")


# ==========================================
# MAIN LOOP
# ==========================================

def main():
    global LAST_UPDATE_ID

    logging.info("MASTER CALL AI PRO V3.2 STARTED")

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

            if AUTO_ENABLED and time.time() >= next_auto:
                if CHAT_IDS:
                    try:
                        report, warning, signal, price = analyze()

                        state = f"{warning}_{signal}"

                        if state not in ("NO WARNING_NO TRADE",):
                            if LAST_ALERT.get("all") != state:
                                for chat_id in list(CHAT_IDS):
                                    try:
                                        send_message(chat_id, report)
                                    except Exception:
                                        logging.exception("Telegram send error")

                                LAST_ALERT["all"] = state

                    except Exception:
                        logging.exception("Auto analysis error")

                next_auto = time.time() + AUTO_INTERVAL

        except Exception:
            logging.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    main()
