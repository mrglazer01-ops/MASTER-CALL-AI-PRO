from flask import Flask, jsonify
from datetime import datetime
import os

app = Flask(__name__)

APP_NAME = "MASTER CALL AI PRO"

@app.route("/")
def home():
    return f"""
    <html>
    <head>
        <title>{APP_NAME}</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            body {{
                background: #080d18;
                color: white;
                font-family: Arial;
                text-align: center;
                padding: 30px;
            }}
            .box {{
                background: #142238;
                padding: 25px;
                border-radius: 15px;
                margin-top: 30px;
            }}
            h1 {{ color: gold; }}
            .status {{ color: #00ff99; }}
        </style>
    </head>
    <body>
        <h1>MASTER CALL AI PRO</h1>
        <p>ADVANCED XAUUSD TRADING SYSTEM</p>
        <div class="box">
            <h2 class="status">SYSTEM ONLINE</h2>
            <p>Dashboard berhasil dijalankan.</p>
            <p>Market: XAUUSD / GOLD</p>
            <p>Mode: DEMO</p>
            <p>Waktu Server: {datetime.utcnow()} UTC</p>
            <p>AI Analysis: BELUM TERHUBUNG</p>
            <p>MT5: BELUM TERHUBUNG</p>
            <p>Telegram: BELUM TERHUBUNG</p>
        </div>
    </body>
    </html>
    """

@app.route("/status")
def status():
    return jsonify({
        "app": APP_NAME,
        "status": "online",
        "market": "XAUUSD",
        "mode": "demo",
        "time": datetime.utcnow().isoformat()
    })

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 10000))
    )
