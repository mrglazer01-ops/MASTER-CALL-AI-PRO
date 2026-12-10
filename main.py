import os
import json
import time
import urllib.request
import urllib.parse

# =================================
# MASTER CALL AI PRO
# =================================

TOKEN = (
    os.getenv("9170799519:AAEqehUEvm79yz_CMDhdftWDU6BnsjAGHi4")
    or os.getenv("9170799519:AAEqehUEvm79yz_CMDhdftWDU6BnsjAGHi4")
    or os.getenv("9170799519:AAEqehUEvm79yz_CMDhdftWDU6BnsjAGHi4")
    or os.getenv("9170799519:AAEqehUEvm79yz_CMDhdftWDU6BnsjAGHi4")
)

if not TOKEN:
    raise RuntimeError("9170799519:AAEqehUEvm79yz_CMDhdftWDU6BnsjAGHi4")

TG_API = f"https://api.telegram.org/bot{TOKEN}/"
GOLD_API = "https://xaus.com/api/v1/spot?compact=1"
# =================================
# START MASTER CALL AI PRO
# =================================

print("MASTER CALL AI PRO STARTING...")

telegram("deleteWebhook", {"drop_pending_updates": "true"})

offset = None

print("TELEGRAM POLLING ACTIVE")

while True:
    try:
        params = {"timeout": 25}

        if offset is not None:
            params["offset"] = offset

        result = telegram("getUpdates", params)

        for update in result.get("result", []):
            offset = update["update_id"] + 1

            if "message" in update:
                proses_pesan(update["message"])

    except Exception as error:
        print("Connection error:", type(error).__name__)
        time.sleep(5)
