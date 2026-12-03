"""XAUUSD signal bot -> Telegram. Run: python bot.py"""
import os, time
import pandas as pd
import requests
from strategy import download, add_signals, INTERVAL

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "YOUR_TELEGRAM_TOKEN")
CHAT_ID = os.getenv("CHAT_ID", "YOUR_CHAT_ID")
MODE = "momentum"           # ya "original"
EXPIRY_TEXT = "5-10 min"    # backtest ke natije dekh kar set karein
CANDLE_SEC = 300
MAX_STALE_SEC = 900         # last candle 15 min se purani ho to market band samjho


def send(msg):
    print(msg)
    if "YOUR_" in TELEGRAM_TOKEN:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      json={"chat_id": CHAT_ID, "text": msg}, timeout=15)
    except Exception as e:
        print("Telegram error:", e)


def closed_candles(df):
    """Abhi jo candle ban rahi hai usay hata deta hai."""
    now = pd.Timestamp.now(tz="UTC")
    idx = df.index.tz_convert("UTC") if df.index.tz else df.index.tz_localize("UTC")
    return df[(idx + pd.Timedelta(seconds=CANDLE_SEC)) <= now]


def sleep_to_next_candle():
    now = time.time()
    time.sleep(CANDLE_SEC - (now % CANDLE_SEC) + 5)   # candle band hone ke 5 sec baad


def main():
    send("✅ XAUUSD signal bot started")
    last_signal_time = None
    while True:
        try:
            df = download(period="5d")
            if df is not None:
                df = closed_candles(df)
            if df is None or len(df) < 60:
                print("Data kam/market band.")
            else:
                last = add_signals(df, MODE).iloc[-1]
                age = (pd.Timestamp.now(tz="UTC") - last.name.tz_convert("UTC")).total_seconds()
                if age > MAX_STALE_SEC:
                    print("Data purana hai (market band ya delay). Skip.")
                elif last["signal"] != 0 and last.name != last_signal_time:
                    last_signal_time = last.name
                    side = "🟢 BUY (CALL)" if last["signal"] == 1 else "🔴 SELL (PUT)"
                    send(f"{side}\nXAUUSD ~{last['Close']:.2f}\nRSI {last['rsi']:.1f}\n"
                         f"Expiry idea: {EXPIRY_TEXT}\n⚠️ Pehle Quotex ka price check karein, "
                         f"signal late ho sakta hai.")
                else:
                    print(f"[{pd.Timestamp.now():%H:%M:%S}] Koi naya signal nahi.")
        except Exception as e:
            print("Error:", e)
        sleep_to_next_candle()


if __name__ == "__main__":
    main()