import os
import json
import time
import urllib.request
import urllib.parse

TOKEN = (
    os.getenv("9170799519:AAHLRWfWJnA7aEQBilmsc2kQ0JOG86pCF7M")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)

API = f"https://api.telegram.org/bot{TOKEN}/"

def telegram(method, data=None):
    payload = urllib.parse.urlencode(data or {}).encode()

    req = urllib.request.Request(
        API + method,
        data=payload
    )

    with urllib.request.urlopen(req, timeout=40) as response:
        return json.loads(response.read().decode())

def kirim(chat_id, pesan):
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": pesan
    })

def proses_pesan(message):
    chat_id = message["chat"]["id"]
    teks = message.get("text", "").strip()

    if teks == "/start":
        kirim(chat_id,
            "🔥 MASTER CALL AI PRO\n\n"
            "Bot berhasil terhubung!\n"
            "Status: ONLINE\n"
            "Market: XAUUSD\n"
            "Mode: DEMO\n\n"
            "Perintah:\n"
            "/start - Mulai bot\n"
            "/status - Cek status\n"
            "/analisa - Status analisis\n\n"
            "AI ANALYSIS: BELUM AKTIF"
        )

    elif teks == "/status":
        kirim(chat_id,
            "MASTER CALL AI PRO\n"
            "Status: ONLINE\n"
            "Telegram: CONNECTED\n"
            "AI: BELUM AKTIF"
        )

    elif teks == "/analisa":
        kirim(chat_id,
            "Analisis XAUUSD belum diaktifkan.\n"
            "Belum ada data harga real-time."
        )

    else:
        kirim(chat_id,
            "Perintah tidak dikenal.\n"
            "Ketik /start untuk melihat menu."
        )

print("MASTER CALL AI PRO STARTING...")

# Hapus webhook lama agar polling dapat digunakan
telegram("deleteWebhook", {"drop_pending_updates": "true"})

offset = None

print("TELEGRAM POLLING ACTIVE")

while True:
    try:
        data = {"timeout": 25}

        if offset is not None:
            data["offset"] = offset

        result = telegram("getUpdates", data)

        for update in result.get("result", []):
            offset = update["update_id"] + 1

            if "message" in update:
                proses_pesan(update["message"])

    except Exception as error:
        print("Connection error:", type(error).__name__)
        time.sleep(5)
