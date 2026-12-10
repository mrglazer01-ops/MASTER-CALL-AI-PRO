import os
import time
import json
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# ==========================================
# MASTER CALL AI PRO V4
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
LAST_UPDATE_ID = 0
LAST_ALERT = {}

TRADING_MODE = "DEMO"
AUTO_TRADING = False
MT5_CONNECTED = False

MAX_LOT = 0.01
MAX_OPEN_POSITIONS = 1
MAX_DAILY_LOSS = 5.0

PAPER_ORDERS = []
NEXT_TICKET = 1000
LAST_AUTO_SIGNAL = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur")

if not API_KEY:
    raise RuntimeError("TWELVE_DATA_API_KEY belum diatur")


# ==========================================
# TELEGRAM
# ==========================================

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
        "text": message
    }

    if keyboard:
        markup = {
            "keyboard": [
                ["📊 ANALISA", "📋 STATUS"],
                ["🟢 DEMO MODE", "🔴 REAL MODE"],
                ["🟢 AUTO ON", "⛔ AUTO OFF"],
                ["🟦 BUY MARKET", "🟥 SELL MARKET"],
                ["🔵 BUY STOP", "🔴 SELL STOP"],
                ["📂 OPEN ORDERS", "❌ CANCEL ALL"],
                ["🛑 STOP ALL"]
            ],
            "resize_keyboard": True
        }

        data["reply_markup"] = json.dumps(markup)

    telegram("sendMessage", data)


# ==========================================
# MARKET DATA
# ==========================================

def request_json(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MasterCallAIPro/4.0"}
    )

    with urllib.request.urlopen(req, timeout=25) as response:
        return json.loads(response.read().decode())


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
        raise RuntimeError("Data candle kurang dari 60")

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

        values.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"])
        ))

    return sum(values[-period:]) / min(period, len(values))


def get_trend(candles):
    closes = [c["close"] for c in candles]

    fast = sma(closes, 20)
    slow = sma(closes, 50)

    if fast > slow and closes[-1] > fast:
        return "BULLISH"

    if fast < slow and closes[-1] < fast:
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


def get_structure(candles):
    highs, lows = get_pivots(candles)

    result = {
        "structure": "UNKNOWN",
        "bos": "NONE",
        "choch": "NOT_CONFIRMED"
    }

    if len(highs) < 2 or len(lows) < 2:
        return result

    ph = highs[-2][1]
    lh = highs[-1][1]

    pl = lows[-2][1]
    ll = lows[-1][1]

    if lh > ph and ll > pl:
        result["structure"] = "HH / HL"

    elif lh < ph and ll < pl:
        result["structure"] = "LH / LL"

    if candles[-1]["close"] > lh:
        result["bos"] = "BULLISH"

    elif candles[-1]["close"] < ll:
        result["bos"] = "BEARISH"

    return result


# ==========================================
# ICT - FVG
# ==========================================

def find_fvg(candles):
    for i in range(len(candles)-1, max(2, len(candles)-20), -1):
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
# LIQUIDITY
# ==========================================

def find_liquidity(candles):
    recent = candles[-21:-1]
    last = candles[-1]

    high = max(c["high"] for c in recent)
    low = min(c["low"] for c in recent)

    if last["high"] > high and last["close"] < high:
        return "BUY-SIDE SWEPT"

    if last["low"] < low and last["close"] > low:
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
            return ("BULLISH", current["low"], current["high"])

        if (
            current["close"] > current["open"]
            and following["close"] < current["low"]
        ):
            return ("BEARISH", current["low"], current["high"])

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

    if institutional == "BUY" and m15 == "BULLISH":
        warning = "PREPARE BUY"

    elif institutional == "SELL" and m15 == "BEARISH":
        warning = "PREPARE SELL"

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

    report = f"""
🔥 MASTER CALL AI PRO V4

MARKET: {SYMBOL}
UTC: {now}

INSTITUTIONAL
H4: {h4}
H1: {h1}
M15: {m15}

SNIPER
M5: {m5}
M1: {m1}

ICT / SMC
STRUCTURE: {structure5['structure']}
BOS M5: {structure5['bos']}
BOS M1: {structure1['bos']}
CHoCH: {structure1['choch']}
LIQUIDITY: {liquidity}

FVG: {fvg}
ORDER BLOCK: {ob}

MSNR
SUPPORT: {support:.2f}
RESISTANCE: {resistance:.2f}
SETUP: {setup}

PRICE: {price:.2f}

WARNING: {warning}
FINAL SIGNAL: {signal}
RULE SCORE: {score}/100
"""

    if signal != "NO TRADE":
        report += f"""
ENTRY: {entry:.2f}
SL: {sl:.2f}
TP1: {tp1:.2f}
TP2: {tp2:.2f}
TP3: {tp3:.2f}
"""

    report += """
MODE: DEMO / SIGNAL ONLY
Harga Twelve Data bukan Bid/Ask broker.
Rule Score bukan probabilitas profit.
Belum terhubung ke MT5 Vantage.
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
        "tp3": tp3
    }


# ==========================================
# DEMO ORDER ENGINE
# ==========================================

def count_open_orders():
    return sum(
        1 for order in PAPER_ORDERS
        if order["status"] == "OPEN"
    )


def create_order(side, order_type, price, volatility):
    global NEXT_TICKET

    if TRADING_MODE != "DEMO":
        return "REAL MODE BELUM TERSEDIA."

    if count_open_orders() >= MAX_OPEN_POSITIONS:
        return "Batas posisi DEMO sudah tercapai."

    if volatility <= 0:
        return "Volatilitas tidak valid."

    entry = price

    if order_type == "BUY STOP":
        entry = price + volatility * 0.5

    elif order_type == "SELL STOP":
        entry = price - volatility * 0.5

    if side == "BUY":
        sl = entry - volatility * 1.5
        tp = entry + volatility * 2.5

    else:
        sl = entry + volatility * 1.5
        tp = entry - volatility * 2.5

    status = "PENDING" if "STOP" in order_type else "OPEN"

    order = {
        "ticket": NEXT_TICKET,
        "side": side,
        "type": order_type,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "lot": MAX_LOT,
        "status": status
    }

    PAPER_ORDERS.append(order)
    NEXT_TICKET += 1

    return f"""
DEMO ORDER BERHASIL DIBUAT

TICKET: {order['ticket']}
TYPE: {order_type}
SIDE: {side}
LOT: {MAX_LOT}
ENTRY: {entry:.2f}
SL: {sl:.2f}
TP: {tp:.2f}

STATUS: {status}

SIMULASI INTERNAL.
BELUM DIKIRIM KE BROKER MT5.
"""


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

    lines = ["MASTER CALL AI PRO - ORDER LIST"]

    for order in PAPER_ORDERS[-20:]:
        lines.append(
            f"""
TICKET: {order['ticket']}
TYPE: {order['type']}
ENTRY: {order['entry']:.2f}
LOT: {order['lot']}
STATUS: {order['status']}
"""
        )

    return "\n".join(lines)


# ==========================================
# TELEGRAM COMMANDS
# ==========================================

def handle_message(message):
    global AUTO_TRADING, TRADING_MODE, LAST_AUTO_SIGNAL

    chat_id = str(message["chat"]["id"])
    CHAT_IDS.add(chat_id)

    command = message.get("text", "").strip()

    if not command:
        return

    if command == "/start":
        send_message(chat_id, """
🔥 MASTER CALL AI PRO V4

BOT ONLINE

Pilih menu di bawah.

Mode awal: DEMO
REAL: TERKUNCI
MT5: BELUM TERHUBUNG
""")

    elif command in ("/analisa", "📊 ANALISA"):
        try:
            result = analyze()
            send_message(chat_id, result["report"])
        except Exception as error:
            logging.exception("Analysis error")
            send_message(chat_id, "ANALYSIS ERROR:\n" + str(error)[:500])

    elif command in ("/status", "📋 STATUS"):
        send_message(chat_id, f"""
MASTER CALL AI PRO V4

BOT: ONLINE
MARKET: {SYMBOL}
MODE: {TRADING_MODE}
AUTO ANALYSIS: ON
AUTO TRADING: {AUTO_TRADING}
MT5 CONNECTED: {MT5_CONNECTED}
OPEN DEMO ORDERS: {count_open_orders()}
MAX LOT: {MAX_LOT}
""")

    elif command in ("🟢 DEMO MODE", "/demo"):
        TRADING_MODE = "DEMO"
        send_message(chat_id, "DEMO MODE AKTIF.")

    elif command in ("🔴 REAL MODE", "/real"):
        send_message(chat_id, """
REAL MODE DITOLAK.

MT5 Vantage belum terhubung.
Eksekusi REAL masih terkunci.
""")

    elif command in ("🟢 AUTO ON", "/auto_on"):
        AUTO_TRADING = True
        send_message(chat_id, """
AUTO TRADING DEMO AKTIF.

Order hanya berupa simulasi.
Tidak ada transaksi broker.
""")

    elif command in ("⛔ AUTO OFF", "/auto_off"):
        AUTO_TRADING = False
        send_message(chat_id, "AUTO TRADING DIMATIKAN.")

    elif command in ("🟦 BUY MARKET", "/buy"):
        try:
            result = analyze()
            send_message(
                chat_id,
                create_order(
                    "BUY", "BUY MARKET",
                    result["price"], result["atr"]
                )
            )
        except Exception as error:
            send_message(chat_id, "ERROR: " + str(error)[:400])

    elif command in ("🟥 SELL MARKET", "/sell"):
        try:
            result = analyze()
            send_message(
                chat_id,
                create_order(
                    "SELL", "SELL MARKET",
                    result["price"], result["atr"]
                )
            )
        except Exception as error:
            send_message(chat_id, "ERROR: " + str(error)[:400])

    elif command in ("🔵 BUY STOP", "/buystop"):
        try:
            result = analyze()
            send_message(
                chat_id,
                create_order(
                    "BUY", "BUY STOP",
                    result["price"], result["atr"]
                )
            )
        except Exception as error:
            send_message(chat_id, "ERROR: " + str(error)[:400])

    elif command in ("🔴 SELL STOP", "/sellstop"):
        try:
            result = analyze()
            send_message(
                chat_id,
                create_order(
                    "SELL", "SELL STOP",
                    result["price"], result["atr"]
                )
            )
        except Exception as error:
            send_message(chat_id, "ERROR: " + str(error)[:400])

    elif command in ("📂 OPEN ORDERS", "/orders"):
        send_message(chat_id, order_report())

    elif command in ("❌ CANCEL ALL", "/cancel"):
        send_message(chat_id, cancel_all())

    elif command in ("🛑 STOP ALL", "/stop"):
        AUTO_TRADING = False
        send_message(
            chat_id,
            "STOP ALL AKTIF.\nAUTO TRADING OFF.\n" + cancel_all()
        )

    else:
        send_message(chat_id, "Perintah tidak dikenal. Ketik /start.")


# ==========================================
# MAIN LOOP
# ==========================================

def main():
    global LAST_UPDATE_ID, LAST_AUTO_SIGNAL

    logging.info("MASTER CALL AI PRO V4 STARTED")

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
                            result["warning"] + "_" +
                            result["signal"]
                        )

                        if state != LAST_ALERT.get("all"):
                            for chat_id in list(CHAT_IDS):
                                send_message(
                                    chat_id,
                                    result["report"]
                                )

                            LAST_ALERT["all"] = state

                        signal = result["signal"]

                        if (
                            AUTO_TRADING
                            and TRADING_MODE == "DEMO"
                            and signal in (
                                "CONFIRMED BUY",
                                "CONFIRMED SELL"
                            )
                            and signal != LAST_AUTO_SIGNAL
                        ):
                            side = (
                                "BUY"
                                if signal == "CONFIRMED BUY"
                                else "SELL"
                            )

                            order_message = create_order(
                                side,
                                side + " MARKET",
                                result["price"],
                                result["atr"]
                            )

                            for chat_id in list(CHAT_IDS):
                                send_message(
                                    chat_id,
                                    "AUTO DEMO:\n" + order_message
                                )

                            LAST_AUTO_SIGNAL = signal

                    except Exception:
                        logging.exception("Auto analysis error")

                next_auto = time.time() + AUTO_INTERVAL

        except Exception:
            logging.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    main()
