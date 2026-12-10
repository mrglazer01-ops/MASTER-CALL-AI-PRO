import os
import time
import json
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# ==========================================
# MASTER CALL AI PRO V3.1
# ICT + SMC + MSNR + SNIPER SCALPING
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
LAST_SIGNAL = {}
LAST_UPDATE_ID = 0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur!")

if not API_KEY:
    raise RuntimeError("TWELVE_DATA_API_KEY belum diatur!")


# ==========================================
# HTTP REQUEST
# ==========================================

def request_json(url, params=None, timeout=20):
    if params:
        url += "?" + urllib.parse.urlencode(params)

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MasterCallAIPro/3.1"}
    )

    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode())


def telegram(method, data=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"

    body = urllib.parse.urlencode(data or {}).encode()

    req = urllib.request.Request(url, data=body)

    with urllib.request.urlopen(req, timeout=25) as response:
        return json.loads(response.read().decode())


def send_message(chat_id, message):
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": message
    })


# ==========================================
# MARKET DATA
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
        raise RuntimeError(data.get("message", "Data candle tidak tersedia"))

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
        raise RuntimeError("Jumlah candle tidak mencukupi")

    # Abaikan candle terakhir yang mungkin belum selesai.
    return candles[:-1]


# ==========================================
# TECHNICAL INDICATORS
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


def trend(candles):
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
# MARKET STRUCTURE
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


def structure(candles):
    highs, lows = get_pivots(candles)

    result = {
        "structure": "UNKNOWN",
        "bos": "NONE",
        "choch": "NONE"
    }

    if len(highs) < 2 or len(lows) < 2:
        return result

    last_high = highs[-1][1]
    previous_high = highs[-2][1]

    last_low = lows[-1][1]
    previous_low = lows[-2][1]

    close = candles[-1]["close"]

    if last_high < previous_high and last_low < previous_low:
        result["structure"] = "LH / LL"

    elif last_high > previous_high and last_low > previous_low:
        result["structure"] = "HH / HL"

    if close > last_high:
        result["bos"] = "BULLISH"

    elif close < last_low:
        result["bos"] = "BEARISH"

    return result


# ==========================================
# ICT: FVG
# ==========================================

def find_fvg(candles):
    for i in range(len(candles)-1, max(1, len(candles)-20), -1):
        first = candles[i-2]
        third = candles[i]

        if first["high"] < third["low"]:
            return (
                f"BULLISH FVG "
                f"{first['high']:.2f}-{third['low']:.2f}"
            )

        if first["low"] > third["high"]:
            return (
                f"BEARISH FVG "
                f"{third['high']:.2f}-{first['low']:.2f}"
            )

    return "NONE"


# ==========================================
# ICT: LIQUIDITY SWEEP
# ==========================================

def liquidity_sweep(candles):
    recent = candles[-20:-1]
    last = candles[-1]

    previous_high = max(c["high"] for c in recent)
    previous_low = min(c["low"] for c in recent)

    if last["high"] > previous_high and last["close"] < previous_high:
        return "BUY-SIDE LIQUIDITY SWEPT"

    if last["low"] < previous_low and last["close"] > previous_low:
        return "SELL-SIDE LIQUIDITY SWEPT"

    return "NONE"


# ==========================================
# ICT: SIMPLE ORDER BLOCK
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
            return f"BULLISH OB {current['low']:.2f}-{current['high']:.2f}"

        if (
            current["close"] > current["open"]
            and following["close"] < current["low"]
        ):
            return f"BEARISH OB {current['low']:.2f}-{current['high']:.2f}"

    return "NONE"


# ==========================================
# MSNR
# ==========================================

def msnr(candles):
    highs, lows = get_pivots(candles)

    support = min(c[1] for c in lows[-5:]) if lows else candles[-1]["low"]
    resistance = max(c[1] for c in highs[-5:]) if highs else candles[-1]["high"]

    last = candles[-1]
    previous = candles[-2]

    setup = "NONE"

    if last["close"] > resistance:
        setup = "BREAKOUT BULLISH"

    elif last["close"] < support:
        setup = "BREAKOUT BEARISH"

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
            "trend": trend(candles)
        }

    h4 = market["H4"]["trend"]
    h1 = market["H1"]["trend"]
    m15 = market["M15"]["trend"]
    m5 = market["M5"]["trend"]
    m1 = market["M1"]["trend"]

    candles = market["M5"]["candles"]
    candles_m1 = market["M1"]["candles"]

    structure_data = structure(candles)

    fvg = find_fvg(candles)
    liquidity = liquidity_sweep(candles)
    order_block = find_order_block(candles)

    support, resistance, setup = msnr(candles)

    price = candles[-1]["close"]
    volatility = atr(candles)

    direction = "NONE"

    if h4 == "BULLISH" and h1 == "BULLISH":
        direction = "BUY"

    elif h4 == "BEARISH" and h1 == "BEARISH":
        direction = "SELL"

    score = 0

    if direction == "BUY":
        score += 30 if m15 == "BULLISH" else 0
        score += 20 if m5 == "BULLISH" else 0
        score += 15 if m1 == "BULLISH" else 0

    elif direction == "SELL":
        score += 30 if m15 == "BEARISH" else 0
        score += 20 if m5 == "BEARISH" else 0
        score += 15 if m1 == "BEARISH" else 0

    if liquidity != "NONE":
        score += 10

    if "FVG" in fvg:
        score += 10

    if "OB" in order_block:
        score += 10

    if setup != "NONE":
        score += 5

    signal = "NO TRADE"

    # Sniper trigger harus searah bias dan ada konfirmasi.
    m1_structure = structure(candles_m1)

    if (
        direction == "BUY"
        and score >= MIN_CONFIDENCE
        and m1_structure["bos"] == "BULLISH"
    ):
        signal = "BUY"

    elif (
        direction == "SELL"
        and score >= MIN_CONFIDENCE
        and m1_structure["bos"] == "BEARISH"
    ):
        signal = "SELL"

    entry = price
    sl = tp1 = tp2 = tp3 = None

    if signal == "BUY":
        sl = entry - volatility * 1.5
        tp1 = entry + volatility * 1.5
        tp2 = entry + volatility * 2.5
        tp3 = entry + volatility * 3.5

    elif signal == "SELL":
        sl = entry + volatility * 1.5
        tp1 = entry - volatility * 1.5
        tp2 = entry - volatility * 2.5
        tp3 = entry - volatility * 3.5

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    report = f"""
🔥 MASTER CALL AI PRO V3.1
INSTITUTIONAL + SNIPER SCALPING

MARKET: {SYMBOL}
DATA UTC: {now}

MULTI TIMEFRAME
H4: {h4}
H1: {h1}
M15: {m15}
M5: {m5}
M1: {m1}

ICT / SMC
STRUCTURE: {structure_data['structure']}
BOS: {structure_data['bos']}
CHoCH: {structure_data['choch']}
LIQUIDITY: {liquidity}

FVG: {fvg}
ORDER BLOCK: {order_block}

MSNR
SUPPORT: {support:.2f}
RESISTANCE: {resistance:.2f}
SETUP: {setup}

SNIPER ENTRY
PRICE: {price:.2f}
SIGNAL: {signal}
RULE SCORE: {score}/100
"""

    if signal in ("BUY", "SELL"):
        report += f"""
ENTRY: {entry:.2f}
STOP LOSS: {sl:.2f}
TP1: {tp1:.2f}
TP2: {tp2:.2f}
TP3: {tp3:.2f}
"""

    else:
        report += "\nALASAN: Konfirmasi sniper entry belum lengkap.\n"

    report += """
MODE: SIGNAL ONLY / DEMO
Twelve Data bukan harga Bid/Ask broker.
Rule Score bukan probabilitas profit.
Tidak ada eksekusi order MT5.
"""

    return report, signal, price


# ==========================================
# TELEGRAM COMMANDS
# ==========================================

def handle_message(message):
    global AUTO_ENABLED

    chat_id = str(message["chat"]["id"])
    text = message.get("text", "").strip()

    if text.startswith("/start"):
        CHAT_IDS.add(chat_id)

        send_message(chat_id, """
🔥 MASTER CALL AI PRO V3.1

Bot berhasil terhubung!

Strategi:
ICT + SMC + MSNR
Institutional + Sniper Scalping

Perintah:
/start
/status
/analisa
/auto_on
/auto_off
""")

    elif text.startswith("/status"):
        send_message(chat_id, f"""
MASTER CALL AI PRO V3.1
STATUS: ONLINE
MARKET: {SYMBOL}
AUTO: {AUTO_ENABLED}
MODE: SIGNAL ONLY / DEMO
""")

    elif text.startswith("/analisa"):
        try:
            report, signal, price = analyze()
            send_message(chat_id, report)
        except Exception as error:
            logging.exception("Analysis error")
            send_message(chat_id, f"ANALISIS ERROR:\n{str(error)[:800]}")

    elif text.startswith("/auto_on"):
        CHAT_IDS.add(chat_id)
        AUTO_ENABLED = True
        send_message(chat_id, "AUTO ANALYSIS AKTIF.")

    elif text.startswith("/auto_off"):
        AUTO_ENABLED = False
        send_message(chat_id, "AUTO ANALYSIS DIMATIKAN.")

    else:
        send_message(chat_id, "Perintah tidak dikenal. Ketik /start.")


# ==========================================
# MAIN LOOP
# ==========================================

def main():
    global LAST_UPDATE_ID

    logging.info("MASTER CALL AI PRO V3.1 STARTED")

    telegram("deleteWebhook", {"drop_pending_updates": "false"})

    info = telegram("getMe")
    logging.info("Bot connected: %s", info)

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
                for chat_id in list(CHAT_IDS):
                    try:
                        report, signal, price = analyze()

                        if signal in ("BUY", "SELL"):
                            state = f"{signal}_{round(price, 2)}"

                            if LAST_SIGNAL.get(chat_id) != state:
                                send_message(chat_id, report)
                                LAST_SIGNAL[chat_id] = state

                    except Exception:
                        logging.exception("Auto analysis error")

                next_auto = time.time() + AUTO_INTERVAL

        except Exception:
            logging.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    main()
