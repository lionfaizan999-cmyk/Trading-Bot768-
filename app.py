"""
Quotex Multi-Asset VIP Trading Signal Bot Server.
Supports Multi-Asset Background Scanning, Calibrated Real-Time Spot Feeds,
On-Demand Currency Queries, Interactive Telegram Bot, Live Charts & PWA.
"""
import sys
import os
import json
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
import time
import socket
import threading
from datetime import datetime, timezone
from flask import Flask, render_template, jsonify, request, send_from_directory

from data_feed import MarketDataFeed, SUPPORTED_ASSETS
from strategy import analyze_market
from telegram_notifier import TelegramNotifier

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
SIGNALS_FILE = os.path.join(BASE_DIR, "signals_history.json")

app = Flask(__name__, template_folder="templates", static_folder="static")


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


lock = threading.Lock()


def load_config():
    default_cfg = {
        "symbol": "XAUUSD",
        "timeframe": "1m",
        "confidence_threshold": 72,
        "data_source": "auto",
        "scan_all_assets": True,
        "price_offsets": {"XAUUSD": 0.0, "EURUSD": 0.0, "GBPUSD": 0.0, "BTCUSD": 0.0},
        "sound_enabled": True,
        "voice_enabled": True,
        "telegram_enabled": False,
        "telegram_token": "",
        "telegram_chat_id": "",
        "martingale_enabled": True,
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                saved = json.load(f)
                default_cfg.update(saved)
                # Upgrade legacy default source to auto Spot calibration
                if default_cfg.get("data_source") not in ("auto", "binance", "yahoo"):
                    default_cfg["data_source"] = "auto"
                return default_cfg
        except Exception:
            pass
    return default_cfg


def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception as e:
        print("Error saving config:", e)


config = load_config()

# Data Feed (Real-time Spot calibrated + optional Quotex manual offsets)
feed = MarketDataFeed(
    default_source=config.get("data_source", "auto"),
    price_offsets=config.get("price_offsets", {}),
)

# Interactive Two-Way Telegram Notifier
notifier = TelegramNotifier(
    token=config.get("telegram_token", ""),
    chat_id=config.get("telegram_chat_id", ""),
    enabled=config.get("telegram_enabled", False),
    data_feed=feed,
    analyze_fn=analyze_market,
)
if notifier.is_configured() and config.get("telegram_enabled", False):
    notifier.start_interactive_listener()

# Global State
state = {
    "current_symbol": config.get("symbol", "XAUUSD"),
    "latest_price": 0.0,
    "current_time": "",
    "active_signal": None,
    "active_signals": {},
    "last_analysis": None,
    "asset_snapshots": {},
    "pending_trades": [],
    "recent_signals": [],
    "stats": {"total_trades": 0, "wins": 0, "losses": 0, "winrate": 0.0},
    "last_signal_candle": {},
}

if os.path.exists(SIGNALS_FILE):
    try:
        with open(SIGNALS_FILE, "r") as f:
            data = json.load(f)
            state["recent_signals"] = data.get("recent_signals", [])
            state["stats"] = data.get("stats", state["stats"])
    except Exception:
        pass


def save_signals_history():
    try:
        with open(SIGNALS_FILE, "w") as f:
            json.dump(
                {
                    "recent_signals": state["recent_signals"][:30],
                    "stats": state["stats"],
                },
                f,
                indent=2,
            )
    except Exception as e:
        print("Error saving signals:", e)


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_expiry_seconds(tf):
    if tf == "1m":
        return 60
    if tf == "5m":
        return 300
    if tf == "15m":
        return 900
    return 60


def _scan_single_asset(symbol, tf, min_conf):
    """Fetch candles, evaluate the just-closed candle, and update asset snapshot."""
    df = feed.get_candles(symbol=symbol, timeframe=tf, limit=90)
    if df is None or df.empty:
        return

    current_price = float(df["Close"].iloc[-1])
    analysis = analyze_market(df, min_confidence=min_conf, use_closed_candle=True)
    diag = feed.get_diagnostics(symbol)
    now_ts = time.time()
    expiry_sec = get_expiry_seconds(tf)
    dec = analysis.get("decimals", SUPPORTED_ASSETS[symbol]["decimals"])

    with lock:
        state["current_time"] = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")

        # Update snapshot for UI tabs across all 4 pairs
        active_sig = state["active_signals"].get(symbol)
        if active_sig:
            rem = int(max(0, active_sig["expiry_time"] - now_ts))
            active_sig["seconds_remaining"] = rem
            if rem <= 0:
                state["active_signals"].pop(symbol, None)
                active_sig = None

        display_signal = active_sig["direction"] if active_sig else analysis["signal"]
        display_conf = active_sig["confidence"] if active_sig else analysis["confidence"]

        state["asset_snapshots"][symbol] = {
            "symbol": symbol,
            "price": round(current_price, dec),
            "decimals": dec,
            "signal": display_signal,
            "confidence": display_conf,
            "timeframe": tf,
            "last_analysis": analysis,
            "diagnostics": diag,
            "updated_at": now_ts,
        }

        if symbol == state["current_symbol"]:
            state["latest_price"] = round(current_price, dec)
            state["last_analysis"] = analysis
            state["active_signal"] = active_sig

        # Trigger new trade if closed-candle setup hit threshold & not already triggered for this candle
        if analysis["signal"] in ("CALL", "PUT"):
            candle_key = f"{symbol}_{tf}_{analysis.get('candle_key', df.index[-2])}"
            if state["last_signal_candle"].get(symbol) != candle_key:
                state["last_signal_candle"][symbol] = candle_key

                new_signal = {
                    "id": int(now_ts * 1000),
                    "symbol": symbol,
                    "timeframe": tf,
                    "direction": analysis["signal"],
                    "confidence": analysis["confidence"],
                    "entry_price": round(current_price, dec),
                    "decimals": dec,
                    "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                    "start_time": now_ts,
                    "expiry_time": now_ts + expiry_sec,
                    "duration_seconds": expiry_sec,
                    "reasons": analysis.get("reasons", []),
                    "status": "ACTIVE",
                }
                state["active_signals"][symbol] = new_signal
                if symbol == state["current_symbol"]:
                    state["active_signal"] = new_signal
                state["pending_trades"].append(new_signal)
                state["asset_snapshots"][symbol]["signal"] = new_signal["direction"]
                state["asset_snapshots"][symbol]["confidence"] = new_signal["confidence"]

                threading.Thread(
                    target=notifier.send_signal,
                    args=(analysis, symbol, tf),
                    daemon=True,
                ).start()


def _settle_completed_trades():
    """Settles expired trades using each trade's OWN calibrated asset price."""
    with lock:
        pending = list(state["pending_trades"])

    if not pending:
        return

    now_ts = time.time()
    still_pending = []
    settled = []

    for trade in pending:
        if now_ts >= trade["expiry_time"]:
            sym = trade.get("symbol", "XAUUSD")
            exit_price = feed.get_latest_price(sym)
            if exit_price <= 0:
                still_pending.append(trade)
                continue

            dec = trade.get("decimals", SUPPORTED_ASSETS.get(sym, {}).get("decimals", 2))
            exit_price = round(float(exit_price), dec)
            entry = trade["entry_price"]
            direction = trade["direction"]

            if direction == "CALL":
                is_win = exit_price > entry
            else:
                is_win = exit_price < entry

            trade["exit_price"] = exit_price
            trade["result"] = "WIN" if is_win else "LOSS"
            trade["status"] = "COMPLETED"
            settled.append((trade, is_win))
        else:
            still_pending.append(trade)

    if settled or len(still_pending) != len(pending):
        with lock:
            # Preserve any trades added concurrently while we fetched exit prices
            settled_ids = {t["id"] for t, _ in settled}
            existing_ids = {t["id"] for t in still_pending}
            extra_new = [
                t for t in state["pending_trades"]
                if t["id"] not in settled_ids and t["id"] not in existing_ids
            ]
            state["pending_trades"] = still_pending + extra_new

            for trade, is_win in settled:
                sym = trade["symbol"]
                stats = state["stats"]
                stats["total_trades"] += 1
                if is_win:
                    stats["wins"] += 1
                else:
                    stats["losses"] += 1
                if stats["total_trades"] > 0:
                    stats["winrate"] = round((stats["wins"] / stats["total_trades"]) * 100, 1)

                state["recent_signals"].insert(0, trade)
                state["recent_signals"] = state["recent_signals"][:30]

                active_for_sym = state["active_signals"].get(sym)
                if active_for_sym and active_for_sym["id"] == trade["id"]:
                    state["active_signals"].pop(sym, None)
                if state["active_signal"] and state["active_signal"]["id"] == trade["id"]:
                    state["active_signal"] = None

                threading.Thread(
                    target=notifier.send_trade_result,
                    args=(trade,),
                    daemon=True,
                ).start()

            if settled:
                save_signals_history()


# Background Multi-Asset Market Monitoring Worker
def market_scanner_loop():
    print("[SCANNER] Multi-asset market scanner background thread active.")
    all_symbols = list(SUPPORTED_ASSETS.keys())
    rr_index = 0

    while True:
        try:
            with lock:
                primary_sym = state["current_symbol"]
                tf = config.get("timeframe", "1m")
                min_conf = int(config.get("confidence_threshold", 72))
                scan_all = bool(config.get("scan_all_assets", True))

            # 1. Always scan active user-selected asset immediately
            _scan_single_asset(primary_sym, tf, min_conf)

            # 2. Round-robin scan the remaining assets so all 4 stay fresh & fire alerts
            if scan_all:
                others = [s for s in all_symbols if s != primary_sym]
                if others:
                    sec_sym = others[rr_index % len(others)]
                    rr_index += 1
                    _scan_single_asset(sec_sym, tf, min_conf)

            # 3. Settle any expired trades cleanly on their own asset price
            _settle_completed_trades()

        except Exception as e:
            print("[SCANNER ERROR]", e)

        time.sleep(1.5)


# --- Routes ---


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/manifest.json")
def serve_manifest():
    return send_from_directory(
        os.path.join(BASE_DIR, "static"),
        "manifest.json",
        mimetype="application/manifest+json",
    )


@app.route("/sw.js")
def serve_sw():
    return send_from_directory(
        os.path.join(BASE_DIR, "static"),
        "sw.js",
        mimetype="application/javascript",
    )


@app.route("/api/symbols")
def get_symbols():
    return jsonify(SUPPORTED_ASSETS)


@app.route("/api/status")
def get_status():
    symbol_req = request.args.get("symbol", state["current_symbol"]).upper()
    if symbol_req in SUPPORTED_ASSETS and symbol_req != state["current_symbol"]:
        with lock:
            state["current_symbol"] = symbol_req
            config["symbol"] = symbol_req
            snap = state["asset_snapshots"].get(symbol_req)
            if snap:
                state["latest_price"] = snap["price"]
                state["last_analysis"] = snap["last_analysis"]
            state["active_signal"] = state["active_signals"].get(symbol_req)
            save_config(config)

    with lock:
        cur_sym = state["current_symbol"]
        local_ip = get_local_ip()
        now_ts = time.time()

        active = state["active_signals"].get(cur_sym)
        if active:
            rem = int(max(0, active["expiry_time"] - now_ts))
            active["seconds_remaining"] = rem
            if rem <= 0:
                state["active_signals"].pop(cur_sym, None)
                active = None
        state["active_signal"] = active

        sym_info = SUPPORTED_ASSETS.get(cur_sym, SUPPORTED_ASSETS["XAUUSD"])
        cur_snap = state["asset_snapshots"].get(cur_sym, {})
        all_assets_summary = {
            s: {
                "price": snap.get("price", 0.0),
                "decimals": snap.get("decimals", 2),
                "signal": snap.get("signal", "WAIT"),
                "confidence": snap.get("confidence", 0),
                "spot_provider": snap.get("diagnostics", {}).get("spot_provider", ""),
            }
            for s, snap in state["asset_snapshots"].items()
        }

        return jsonify(
            {
                "status": "online",
                "symbol": cur_sym,
                "symbol_info": sym_info,
                "supported_symbols": SUPPORTED_ASSETS,
                "timeframe": config.get("timeframe", "1m"),
                "confidence_threshold": config.get("confidence_threshold", 72),
                "data_source": config.get("data_source", "auto"),
                "scan_all_assets": config.get("scan_all_assets", True),
                "price_offset": feed.get_price_offset(cur_sym),
                "diagnostics": cur_snap.get("diagnostics", feed.get_diagnostics(cur_sym)),
                "latest_price": state["latest_price"],
                "current_time": state["current_time"],
                "active_signal": active,
                "last_analysis": state["last_analysis"],
                "all_assets": all_assets_summary,
                "stats": state["stats"],
                "recent_signals": state["recent_signals"][:15],
                "network": {
                    "local_ip": local_ip,
                    "url": f"http://{local_ip}:5000",
                },
                "config": {
                    "sound_enabled": config.get("sound_enabled", True),
                    "voice_enabled": config.get("voice_enabled", True),
                    "telegram_enabled": config.get("telegram_enabled", False),
                    "has_telegram_creds": notifier.is_configured(),
                    "confidence_threshold": config.get("confidence_threshold", 72),
                    "data_source": config.get("data_source", "auto"),
                    "scan_all_assets": config.get("scan_all_assets", True),
                },
            }
        )


@app.route("/api/calibrate_price", methods=["POST"])
def calibrate_price():
    """Matches bot price exactly to the user's live Quotex screen price via constant offset."""
    global config
    data = request.json or {}
    symbol = str(data.get("symbol", state["current_symbol"])).upper()
    if symbol not in SUPPORTED_ASSETS:
        return jsonify({"success": False, "error": "Unsupported symbol"}), 400

    dec = SUPPORTED_ASSETS[symbol]["decimals"]
    if data.get("reset"):
        offset = 0.0
    else:
        try:
            quotex_price = float(data.get("quotex_price"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid Quotex price"}), 400

        raw_price, _ = feed.get_raw_spot_price(symbol)
        if raw_price <= 0:
            return jsonify({"success": False, "error": "Live spot price unavailable"}), 503
        offset = round(quotex_price - raw_price, dec + 1)

    feed.set_price_offset(symbol, offset)
    config.setdefault("price_offsets", {})[symbol] = offset
    save_config(config)

    new_price = round(feed.get_latest_price(symbol), dec)
    with lock:
        if symbol == state["current_symbol"]:
            state["latest_price"] = new_price
        if symbol in state["asset_snapshots"]:
            state["asset_snapshots"][symbol]["price"] = new_price

    return jsonify(
        {
            "success": True,
            "symbol": symbol,
            "offset": offset,
            "calibrated_price": new_price,
        }
    )


@app.route("/api/analyze")
def on_demand_analyze():
    symbol = request.args.get("symbol", state["current_symbol"]).upper()
    tf = request.args.get("timeframe", config.get("timeframe", "1m"))
    min_conf = int(request.args.get("min_confidence", config.get("confidence_threshold", 72)))

    df = feed.get_candles(symbol=symbol, timeframe=tf, limit=90)
    if df is None or df.empty:
        return jsonify({"error": f"Cannot fetch data for {symbol}"}), 400

    # Evaluate closed candle first for maximum stability; if forming candle also scores stronger, check it
    analysis_closed = analyze_market(df, min_confidence=min_conf, use_closed_candle=True)
    analysis_live = analyze_market(df, min_confidence=min_conf, use_closed_candle=False)
    analysis = analysis_live if analysis_live["confidence"] > analysis_closed["confidence"] else analysis_closed

    return jsonify(
        {
            "symbol": symbol,
            "timeframe": tf,
            "analysis": analysis,
            "diagnostics": feed.get_diagnostics(symbol),
        }
    )


@app.route("/api/candles")
def get_candles():
    sym = request.args.get("symbol", state["current_symbol"]).upper()
    tf = request.args.get("timeframe", config.get("timeframe", "1m"))
    df = feed.get_candles(symbol=sym, timeframe=tf, limit=60)
    if df is None or df.empty:
        return jsonify([])

    candles = []
    for ts, row in df.iterrows():
        candles.append(
            {
                "time": int(ts.timestamp() * 1000),
                "open": float(row["Open"]),
                "high": float(row["High"]),
                "low": float(row["Low"]),
                "close": float(row["Close"]),
                "volume": float(row.get("Volume", 0)),
            }
        )
    return jsonify(candles)


@app.route("/api/settings", methods=["POST"])
def update_settings():
    global config
    data = request.json or {}

    if "symbol" in data and data["symbol"] in SUPPORTED_ASSETS:
        config["symbol"] = data["symbol"]
        state["current_symbol"] = data["symbol"]
    if "timeframe" in data:
        config["timeframe"] = data["timeframe"]
    if "confidence_threshold" in data:
        config["confidence_threshold"] = int(data["confidence_threshold"])
    if "data_source" in data:
        config["data_source"] = data["data_source"]
        feed.source = config["data_source"]
    if "scan_all_assets" in data:
        config["scan_all_assets"] = bool(data["scan_all_assets"])
    if "sound_enabled" in data:
        config["sound_enabled"] = bool(data["sound_enabled"])
    if "voice_enabled" in data:
        config["voice_enabled"] = bool(data["voice_enabled"])
    if "telegram_enabled" in data:
        config["telegram_enabled"] = bool(data["telegram_enabled"])
    if "telegram_token" in data and data["telegram_token"]:
        config["telegram_token"] = data["telegram_token"].strip()
    if "telegram_chat_id" in data and data["telegram_chat_id"]:
        config["telegram_chat_id"] = data["telegram_chat_id"].strip()

    notifier.update_config(
        token=config.get("telegram_token", ""),
        chat_id=config.get("telegram_chat_id", ""),
        enabled=config.get("telegram_enabled", False),
    )

    save_config(config)
    return jsonify({"success": True, "config": config})


@app.route("/api/test_telegram", methods=["POST"])
def test_telegram():
    data = request.json or {}
    token = data.get("telegram_token", config.get("telegram_token", ""))
    chat_id = data.get("telegram_chat_id", config.get("telegram_chat_id", ""))

    test_notifier = TelegramNotifier(token=token, chat_id=chat_id, enabled=True)
    msg = (
        "🤖 *QUOTEX BOT TEST ALERT*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ Interactive Telegram Bot connected successfully!\n\n"
        "Send `/signal` or click any command below to get instant on-demand analysis for any currency!"
    )
    keyboard = {
        "inline_keyboard": [
            [
                {"text": "🪙 Analyze Gold (XAUUSD)", "callback_data": "asset:XAUUSD"},
                {"text": "💶 Analyze EUR/USD", "callback_data": "asset:EURUSD"},
            ]
        ]
    }
    test_notifier._send_raw(chat_id, msg, keyboard)
    return jsonify({"success": True, "message": "Test message sent"})


@app.route("/api/reset_stats", methods=["POST"])
def reset_stats():
    with lock:
        state["stats"] = {"total_trades": 0, "wins": 0, "losses": 0, "winrate": 0.0}
        state["recent_signals"] = []
        save_signals_history()
    return jsonify({"success": True})


if __name__ == "__main__":
    t = threading.Thread(target=market_scanner_loop, daemon=True)
    t.start()

    local_ip = get_local_ip()
    print("=" * 60)
    print("  [BOT] QUOTEX MULTI-ASSET VIP SIGNAL BOT IS RUNNING")
    print("=" * 60)
    print("  Laptop / Local:   http://localhost:5000")
    print(f"  Android / Wi-Fi:  http://{local_ip}:5000")
    print("=" * 60)

    app.run(host="0.0.0.0", port=5000, debug=False)
