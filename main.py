import os
import json
import time
import logging
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

# ==========================================
# MASTER CALL AI PRO V3
# ICT + SMC + MSNR + MULTI TIMEFRAME
# ==========================================

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
API_KEY = os.getenv("TWELVE_DATA_API_KEY")

SYMBOL = os.getenv("TWELVE_DATA_SYMBOL", "XAU/USD")
AUTO_INTERVAL = max(60, int(os.getenv("AUTO_INTERVAL_SECONDS", "60")))
MIN_CONFIDENCE = int(os.getenv("MIN_CONFIDENCE", "75"))

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur!")

if not API_KEY:
    raise RuntimeError("TWELVE_DATA_API_KEY belum diatur!")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

log = logging.getLogger("MASTER_CALL")

TG = f"https://api.telegram.org/bot{TOKEN}/"
TD = "https://api.twelvedata.com/time_series"

TIMEFRAMES = {
    "M1": "1min",
    "M5": "5min",
    "M15": "15min",
    "H1": "1h",
    "H4": "4h"
}

LAST_UPDATE = 0
CHAT_IDS = set()
LAST_ALERT = {}
AUTO_ENABLED = True


# ==========================================
# HTTP
# ==========================================

def request_json(url, data=None, timeout=25):
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "MasterCallAIPro/3.0"}
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())

    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {body[:300]}")


def telegram(method, payload=None):
    url = TG + method
    data = None

    if payload is not None:
        data = urllib.parse.urlencode(payload).encode()

    result = request_json(url, data)

    if not result.get("ok"):
        raise RuntimeError(str(result))

    return result.get("result")


def send(chat_id, message):
    telegram("sendMessage", {
        "chat_id": str(chat_id),
        "text": message[:4000]
    })


# ==========================================
# DATA CANDLE
# ==========================================

def get_candles(tf, size=100):

    if tf not in TIMEFRAMES:
        raise RuntimeError("Timeframe tidak dikenal!")

    params = {
        "symbol": SYMBOL,
        "interval": TIMEFRAMES[tf],
        "outputsize": str(size),
        "timezone": "UTC",
        "apikey": API_KEY
    }

    url = TD + "?" + urllib.parse.urlencode(params)
    result = request_json(url)

    if "values" not in result:
        raise RuntimeError(
            result.get("message", str(result))
        )

    candles = []

    for x in reversed(result["values"]):
        try:
            candles.append({
                "time": x["datetime"],
                "open": float(x["open"]),
                "high": float(x["high"]),
                "low": float(x["low"]),
                "close": float(x["close"])
            })
        except (KeyError, ValueError, TypeError):
            continue

    if len(candles) < 55:
        raise RuntimeError(
            f"Data {tf} tidak cukup: {len(candles)} candle"
        )

    return candles


# ==========================================
# INDIKATOR
# ==========================================

def sma(values, period):
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def atr(candles, period=14):

    tr = []

    for i in range(1, len(candles)):
        c = candles[i]
        previous = candles[i-1]["close"]

        tr.append(max(
            c["high"] - c["low"],
            abs(c["high"] - previous),
            abs(c["low"] - previous)
        ))

    if len(tr) < period:
        return None

    return sum(tr[-period:]) / period


def get_trend(candles):

    closes = [x["close"] for x in candles]

    ma20 = sma(closes, 20)
    ma50 = sma(closes, 50)

    price = closes[-1]

    if price > ma20 and ma20 > ma50:
        return "BULLISH"

    if price < ma20 and ma20 < ma50:
        return "BEARISH"

    return "SIDEWAYS"


# ==========================================
# MARKET STRUCTURE
# ==========================================

def pivots(candles):

    highs = []
    lows = []

    for i in range(2, len(candles)-2):

        high = candles[i]["high"]
        low = candles[i]["low"]

        if all(
            high > candles[j]["high"]
            for j in range(i-2, i)
        ) and all(
            high >= candles[j]["high"]
            for j in range(i+1, i+3)
        ):
            highs.append(high)

        if all(
            low < candles[j]["low"]
            for j in range(i-2, i)
        ) and all(
            low <= candles[j]["low"]
            for j in range(i+1, i+3)
        ):
            lows.append(low)

    return highs, lows


def market_structure(candles):

    highs, lows = pivots(candles)

    price = candles[-1]["close"]

    label = "RANGE"

    if len(highs) >= 2 and len(lows) >= 2:

        if highs[-1] > highs[-2] and lows[-1] > lows[-2]:
            label = "HH / HL"

        elif highs[-1] < highs[-2] and lows[-1] < lows[-2]:
            label = "LH / LL"

    swing_high = highs[-1] if highs else None
    swing_low = lows[-1] if lows else None

    bos = "NONE"
    choch = "NONE"

    if swing_high and price > swing_high:
        bos = "BULLISH BOS"

        if label == "LH / LL":
            choch = "BULLISH CHoCH"

    elif swing_low and price < swing_low:
        bos = "BEARISH BOS"

        if label == "HH / HL":
            choch = "BEARISH CHoCH"

    return {
        "label": label,
        "bos": bos,
        "choch": choch,
        "high": swing_high,
        "low": swing_low
    }


# ==========================================
# LIQUIDITY SWEEP
# ==========================================

def liquidity_sweep(candles, structure):

    c = candles[-1]

    high = structure["high"]
    low = structure["low"]

    if high and c["high"] > high and c["close"] < high:
        return "BEARISH SWEEP"

    if low and c["low"] < low and c["close"] > low:
        return "BULLISH SWEEP"

    return "NONE"


# ==========================================
# FAIR VALUE GAP
# ==========================================

def find_fvg(candles):

    for i in range(len(candles)-1, max(1, len(candles)-16), -1):

        a = candles[i-2]
        c = candles[i]

        if c["low"] > a["high"]:
            return {
                "type": "BULLISH FVG",
                "low": a["high"],
                "high": c["low"]
            }

        if c["high"] < a["low"]:
            return {
                "type": "BEARISH FVG",
                "low": c["high"],
                "high": a["low"]
            }

    return None


# ==========================================
# ORDER BLOCK
# ==========================================

def find_ob(candles, structure):

    bos = structure["bos"]

    for i in range(len(candles)-2, max(-1, len(candles)-8), -1):

        c = candles[i]

        if bos == "BULLISH BOS" and c["close"] < c["open"]:
            return {
                "type": "BULLISH OB",
                "low": c["low"],
                "high": c["high"]
            }

        if bos == "BEARISH BOS" and c["close"] > c["open"]:
            return {
                "type": "BEARISH OB",
                "low": c["low"],
                "high": c["high"]
            }

    return None


# ==========================================
# MSNR
# ==========================================

def msnr_levels(candles):

    highs, lows = pivots(candles[-60:])
    price = candles[-1]["close"]

    supports = [x for x in lows if x < price]
    resistances = [x for x in highs if x > price]

    support = (
        max(supports)
        if supports
        else min(x["low"] for x in candles[-20:])
    )

    resistance = (
        min(resistances)
        if resistances
        else max(x["high"] for x in candles[-20:])
    )

    return support, resistance


def msnr_signal(candles, support, resistance):

    c = candles[-1]

    body = max(abs(c["close"] - c["open"]), 0.000001)

    lower_wick = min(c["open"], c["close"]) - c["low"]
    upper_wick = c["high"] - max(c["open"], c["close"])

    tolerance = max(
        (resistance-support)*0.08,
        c["close"]*0.0005
    )

    if (
        abs(c["low"]-support) <= tolerance
        and lower_wick >= body*1.3
        and c["close"] > c["open"]
    ):
        return "BULLISH REJECTION"

    if (
        abs(c["high"]-resistance) <= tolerance
        and upper_wick >= body*1.3
        and c["close"] < c["open"]
    ):
        return "BEARISH REJECTION"

    previous = candles[-2]

    if previous["close"] <= resistance and c["close"] > resistance:
        return "BULLISH BREAKOUT"

    if previous["close"] >= support and c["close"] < support:
        return "BEARISH BREAKDOWN"

    return "NONE"


# ==========================================
# MASTER ANALYSIS
# ==========================================

def analyze():

    raw = {
        tf: get_candles(tf, 100)
        for tf in TIMEFRAMES
    }

    # Abaikan candle terbaru yang mungkin masih berjalan.
    data = {
        tf: candles[:-1]
        for tf, candles in raw.items()
    }

    trends = {
        tf: get_trend(data[tf])
        for tf in TIMEFRAMES
    }

    m5 = data["M5"]

    structure = market_structure(m5)
    sweep = liquidity_sweep(m5, structure)
    fvg = find_fvg(m5)
    ob = find_ob(m5, structure)

    support, resistance = msnr_levels(m5)
    msnr = msnr_signal(m5, support, resistance)

    bull = 0
    bear = 0

    weights = {
        "H4": 20,
        "H1": 20,
        "M15": 15,
        "M5": 10,
        "M1": 5
    }

    for tf, weight in weights.items():

        if trends[tf] == "BULLISH":
            bull += weight

        elif trends[tf] == "BEARISH":
            bear += weight

    if structure["bos"] == "BULLISH BOS" or structure["choch"] == "BULLISH CHoCH":
        bull += 12

    if structure["bos"] == "BEARISH BOS" or structure["choch"] == "BEARISH CHoCH":
        bear += 12

    if sweep == "BULLISH SWEEP":
        bull += 10

    if sweep == "BEARISH SWEEP":
        bear += 10

    if fvg and fvg["type"] == "BULLISH FVG":
        bull += 6

    if fvg and fvg["type"] == "BEARISH FVG":
        bear += 6

    if ob and ob["type"] == "BULLISH OB":
        bull += 5

    if ob and ob["type"] == "BEARISH OB":
        bear += 5

    if msnr in ("BULLISH REJECTION", "BULLISH BREAKOUT"):
        bull += 12

    if msnr in ("BEARISH REJECTION", "BEARISH BREAKDOWN"):
        bear += 12

    bull_aligned = all(
        trends[t] == "BULLISH"
        for t in ("H4", "H1", "M15", "M5", "M1")
    )

    bear_aligned = all(
        trends[t] == "BEARISH"
        for t in ("H4", "H1", "M15", "M5", "M1")
    )

    bull_trigger = (
        structure["bos"] == "BULLISH BOS"
        or structure["choch"] == "BULLISH CHoCH"
        or sweep == "BULLISH SWEEP"
        or msnr in ("BULLISH REJECTION", "BULLISH BREAKOUT")
    )

    bear_trigger = (
        structure["bos"] == "BEARISH BOS"
        or structure["choch"] == "BEARISH CHoCH"
        or sweep == "BEARISH SWEEP"
        or msnr in ("BEARISH REJECTION", "BEARISH BREAKDOWN")
    )

    signal = "NO TRADE"
    score = max(bull, bear)

    direction = None

    if bull_aligned and bull_trigger and bull >= MIN_CONFIDENCE:
        signal = "BUY"
        direction = "BUY"
        score = bull

    elif bear_aligned and bear_trigger and bear >= MIN_CONFIDENCE:
        signal = "SELL"
        direction = "SELL"
        score = bear

    price = data["M1"][-1]["close"]
    atr_value = atr(m5) or max(price*0.002, 0.1)

    sl = None
    tps = []

    if direction == "BUY":

        reference = min(
            support,
            structure["low"] or support
        )

        sl = min(
            reference-atr_value*0.25,
            price-atr_value
        )

        risk = price-sl

        tps = [
            price+risk,
            price+2*risk,
            price+3*risk
        ]

    elif direction == "SELL":

        reference = max(
            resistance,
            structure["high"] or resistance
        )

        sl = max(
            reference+atr_value*0.25,
            price+atr_value
        )

        risk = sl-price

        tps = [
            price-risk,
            price-2*risk,
            price-3*risk
        ]

    return {
        "trends": trends,
        "structure": structure,
        "sweep": sweep,
        "fvg": fvg,
        "ob": ob,
        "support": support,
        "resistance": resistance,
        "msnr": msnr,
        "price": price,
        "signal": signal,
        "score": min(100, score),
        "sl": sl,
        "tps": tps,
        "time": data["M1"][-1]["time"]
    }


# ==========================================
# REPORT
# ==========================================

def number(x):

    if x is None:
        return "—"

    return f"{x:.2f}"


def make_report(r):

    s = r["structure"]
    f = r["fvg"]
    ob = r["ob"]
    t = r["trends"]

    lines = [
        "🔥 MASTER CALL AI PRO V3",
        f"MARKET: {SYMBOL}",
        "STRATEGY: ICT + SMC + MSNR",
        f"DATA UTC: {r['time']}",
        "",
        "MULTI TIMEFRAME",
        f"H4: {t['H4']}",
        f"H1: {t['H1']}",
        f"M15: {t['M15']}",
        f"M5: {t['M5']}",
        f"M1: {t['M1']}",
        "",
        "ICT / SMC",
        f"STRUCTURE: {s['label']}",
        f"BOS: {s['bos']}",
        f"CHoCH: {s['choch']}",
        f"LIQUIDITY: {r['sweep']}",
        "",
        "FVG: " + (
            f"{f['type']} {number(f['low'])}-{number(f['high'])}"
            if f else "NONE"
        ),
        "ORDER BLOCK: " + (
            f"{ob['type']} {number(ob['low'])}-{number(ob['high'])}"
            if ob else "NONE"
        ),
        "",
        "MSNR",
        f"SUPPORT: {number(r['support'])}",
        f"RESISTANCE: {number(r['resistance'])}",
        f"SETUP: {r['msnr']}",
        "",
        f"PRICE: {number(r['price'])}",
        f"SIGNAL: {r['signal']}",
        f"RULE SCORE: {r['score']}/100"
    ]

    if r["signal"] in ("BUY", "SELL"):

        lines.extend([
            f"ENTRY: {number(r['price'])}",
            f"STOP LOSS: {number(r['sl'])}",
            f"TP1: {number(r['tps'][0])}",
            f"TP2: {number(r['tps'][1])}",
            f"TP3: {number(r['tps'][2])}"
        ])

    else:
        lines.append(
            "ALASAN: Konfirmasi multi-timeframe dan setup belum lengkap."
        )

    lines.extend([
        "",
        "Mode: SIGNAL ONLY / DEMO",
        "Harga Twelve Data bukan Bid/Ask broker.",
        "Rule Score bukan probabilitas profit.",
        "Tidak ada eksekusi order MT5."
    ])

    return "\n".join(lines)


# ==========================================
# CANDLE COMMAND
# ==========================================

def candle_report(tf):

    candles = get_candles(tf, 10)

    lines = [
        "MASTER CALL AI PRO",
        f"CANDLE {SYMBOL} {tf}",
        "========================"
    ]

    for c in candles[-5:]:

        lines.extend([
            "",
            f"Waktu UTC: {c['time']}",
            f"Open: {c['open']}",
            f"High: {c['high']}",
            f"Low: {c['low']}",
            f"Close: {c['close']}"
        ])

    return "\n".join(lines)


# ==========================================
# TELEGRAM COMMAND
# ==========================================

def help_text():

    return (
        "🔥 MASTER CALL AI PRO V3\n\n"
        "/start - Mulai bot\n"
        "/status - Status bot\n"
        "/analisa - Analisis ICT SMC MSNR\n"
        "/candle M1 - Candle M1\n"
        "/candle M5 - Candle M5\n"
        "/candle M15 - Candle M15\n"
        "/candle H1 - Candle H1\n"
        "/candle H4 - Candle H4\n"
        "/auto_on - Aktifkan analisis otomatis\n"
        "/auto_off - Matikan analisis otomatis\n"
        "/help - Bantuan"
    )


def handle_update(update):

    global AUTO_ENABLED

    msg = update.get("message")

    if not msg or "text" not in msg:
        return

    chat = msg["chat"]["id"]
    text_in = msg["text"].strip()

    parts = text_in.split()
    command = parts[0].lower()

    if command in ("/start", "/help"):

        CHAT_IDS.add(chat)
        send(chat, help_text())
        return

    if command == "/status":

        send(
            chat,
            "🔥 MASTER CALL AI PRO V3\n"
            "STATUS: ONLINE\n"
            f"MARKET: {SYMBOL}\n"
            "DATA: Twelve Data\n"
            "TIMEFRAME: M1 M5 M15 H1 H4\n"
            f"AUTO: {'ON' if AUTO_ENABLED else 'OFF'}\n"
            "MODE: DEMO"
        )
        return

    if command == "/auto_on":

        AUTO_ENABLED = True
        CHAT_IDS.add(chat)

        send(chat, "✅ Auto Analysis aktif.")
        return

    if command == "/auto_off":

        AUTO_ENABLED = False

        send(chat, "⏸️ Auto Analysis dimatikan.")
        return

    if command == "/analisa":

        send(chat, "⏳ Menghitung analisis ICT + SMC + MSNR...")

        try:
            result = analyze()
            send(chat, make_report(result))

        except Exception as e:
            log.exception("Analysis error")
            send(chat, f"❌ Analisis gagal: {str(e)[:700]}")

        return

    if command == "/candle":

        tf = parts[1].upper() if len(parts) > 1 else ""

        try:
            send(chat, candle_report(tf))

        except Exception as e:
            send(chat, f"❌ Candle error: {str(e)[:700]}")

        return

    send(chat, "Perintah tidak dikenal. Ketik /help.")


# ==========================================
# AUTO SIGNAL
# ==========================================

def auto_analysis():

    if not AUTO_ENABLED or not CHAT_IDS:
        return

    try:

        result = analyze()

        signal = result["signal"]
        score = result["score"]

        for chat in list(CHAT_IDS):

            if signal in ("BUY", "SELL"):

                current = f"{signal}:{score//5}"

                if LAST_ALERT.get(chat) != current:

                    send(
                        chat,
                        "🚨 SINYAL BARU MASTER CALL AI PRO\n\n"
                        + make_report(result)
                    )

                    LAST_ALERT[chat] = current

            else:

                LAST_ALERT[chat] = "NO TRADE"

    except Exception:
        log.exception("Auto analysis error")


# ==========================================
# MAIN LOOP
# ==========================================

def main():

    global LAST_UPDATE

    log.info("MASTER CALL AI PRO V3 STARTING")

    me = telegram("getMe")

    log.info("Connected: %s", me.get("username"))

    telegram("deleteWebhook", {
        "drop_pending_updates": "false"
    })

    next_auto = time.time() + 10

    while True:

        try:

            updates = telegram("getUpdates", {
                "offset": LAST_UPDATE+1,
                "timeout": 20,
                "allowed_updates": json.dumps(["message"])
            })

            for update in updates:

                LAST_UPDATE = max(
                    LAST_UPDATE,
                    update["update_id"]
                )

                handle_update(update)

        except Exception:
            log.exception("Telegram polling error")
            time.sleep(3)

        if time.time() >= next_auto:

            auto_analysis()
            next_auto = time.time() + AUTO_INTERVAL


if __name__ == "__main__":
    main()
