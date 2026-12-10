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
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TOKEN")
)

if not TOKEN:
    raise RuntimeError("BOT_TOKEN belum diatur!")

TG_API = f"https://api.telegram.org/bot{TOKEN}/"
GOLD_API = "https://xaus.com/api/v1/spot?compact=1"
