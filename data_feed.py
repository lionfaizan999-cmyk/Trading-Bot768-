"""
Multi-Asset Real-Time Market Data Feed for Quotex VIP Signal Bot.
Uses institutional Spot feeds (Swissquote BBO, TradingView, Kraken, Coinbase, Binance)
with dynamic basis calibration and live forming-candle tick updates so prices match
real-time Quotex Spot quotes accurately across XAUUSD, EURUSD, GBPUSD, and BTCUSD.
"""
import time
import threading
import requests
import pandas as pd

SUPPORTED_ASSETS = {
    "XAUUSD": {
        "name": "Gold / USD",
        "swissquote": "XAU/USD",
        "tv_market": "cfd",
        "tv_ticker": "OANDA:XAUUSD",
        "binance": "PAXGUSDT",
        "kraken": "PAXGUSD",
        "yahoo": "GC=F",
        "icon": "🪙",
        "decimals": 2,
    },
    "EURUSD": {
        "name": "EUR / USD",
        "swissquote": "EUR/USD",
        "tv_market": "forex",
        "tv_ticker": "FX:EURUSD",
        "kraken": "ZEURZUSD",
        "binance": "EURUSDT",
        "yahoo": "EURUSD=X",
        "icon": "💶",
        "decimals": 5,
    },
    "GBPUSD": {
        "name": "GBP / USD",
        "swissquote": "GBP/USD",
        "tv_market": "forex",
        "tv_ticker": "FX:GBPUSD",
        "kraken": "ZGBPZUSD",
        "binance": None,  # GBPUSDT was delisted / stale on Binance
        "yahoo": "GBPUSD=X",
        "icon": "💷",
        "decimals": 5,
    },
    "BTCUSD": {
        "name": "Bitcoin / USD",
        "coinbase": "BTC-USD",
        "kraken": "XXBTZUSD",
        "binance": "BTCUSDT",
        "yahoo": "BTC-USD",
        "icon": "₿",
        "decimals": 1,
    },
}


class MarketDataFeed:
    """Thread-safe multi-source Spot market data feed with Quotex offset calibration."""

    def __init__(self, default_source="auto", price_offsets=None):
        self.source = default_source or "auto"
        self.price_offsets = dict(price_offsets or {})
        self._lock = threading.Lock()
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0"})

        self.candle_cache = {}
        self.candle_cache_time = {}
        self.spot_cache = {}
        self.spot_cache_time = {}
        self.last_diagnostics = {}

    def set_price_offset(self, symbol, offset):
        symbol = symbol.upper()
        with self._lock:
            self.price_offsets[symbol] = float(offset)

    def get_price_offset(self, symbol):
        symbol = symbol.upper()
        with self._lock:
            return float(self.price_offsets.get(symbol, 0.0))

    def get_supported_assets(self):
        return SUPPORTED_ASSETS

    def get_diagnostics(self, symbol):
        return dict(self.last_diagnostics.get(symbol.upper(), {}))

    # ------------------------------------------------------------------
    # Real-Time Sub-Second Spot Quote Layer
    # ------------------------------------------------------------------
    def get_raw_spot_price(self, symbol="XAUUSD"):
        """Fetch raw institutional/spot mid-price (without user Quotex offset)."""
        symbol = symbol.upper()
        if symbol not in SUPPORTED_ASSETS:
            symbol = "XAUUSD"

        now = time.time()
        with self._lock:
            if symbol in self.spot_cache and (now - self.spot_cache_time.get(symbol, 0)) < 1.0:
                return self.spot_cache[symbol]

        info = SUPPORTED_ASSETS[symbol]
        price = None
        provider = None

        if self.source != "yahoo":
            # 1. Forex / Gold Spot via Swissquote live BBO
            if info.get("swissquote"):
                price, is_fresh = self._fetch_swissquote_spot(info["swissquote"])
                if price is not None:
                    provider = "Swissquote Live Spot" if is_fresh else "Swissquote (Last Close)"

            # 2. TradingView real-time spot scanner fallback for FX/Gold
            if price is None and info.get("tv_ticker"):
                price = self._fetch_tv_spot(info["tv_market"], info["tv_ticker"])
                if price is not None:
                    provider = "TradingView Spot"

            # 3. BTC Spot via Coinbase -> Kraken -> Binance
            if price is None and info.get("coinbase"):
                price = self._fetch_coinbase_ticker(info["coinbase"])
                if price is not None:
                    provider = "Coinbase Spot"

            if price is None and info.get("kraken"):
                price = self._fetch_kraken_ticker(info["kraken"])
                if price is not None:
                    provider = "Kraken Spot"

            if price is None and info.get("binance"):
                price = self._fetch_binance_ticker(info["binance"])
                if price is not None:
                    provider = "Binance"

        if price is None and info.get("yahoo"):
            price = self._fetch_yahoo_spot(info["yahoo"])
            if price is not None:
                provider = "Yahoo Finance"

        if price is not None:
            result = (float(price), provider or "Unknown")
            with self._lock:
                self.spot_cache[symbol] = result
                self.spot_cache_time[symbol] = now
            return result

        with self._lock:
            return self.spot_cache.get(symbol, (0.0, "Unavailable"))

    def get_latest_price(self, symbol="XAUUSD"):
        """Return calibrated live price (raw spot + user Quotex offset)."""
        symbol = symbol.upper()
        raw_price, provider = self.get_raw_spot_price(symbol)
        offset = self.get_price_offset(symbol)
        if raw_price > 0:
            return raw_price + offset
        df = self.get_candles(symbol, timeframe="1m", limit=3)
        if df is not None and not df.empty:
            return float(df["Close"].iloc[-1])
        return 0.0

    # ------------------------------------------------------------------
    # OHLCV Candle Layer (Calibrated to Live Spot + Live Tick Sync)
    # ------------------------------------------------------------------
    def get_candles(self, symbol="XAUUSD", timeframe="1m", limit=80):
        symbol = symbol.upper()
        if symbol not in SUPPORTED_ASSETS:
            symbol = "XAUUSD"

        now = time.time()
        cache_key = f"{symbol}_{self.source}_{timeframe}_{limit}"

        with self._lock:
            cached_df = self.candle_cache.get(cache_key)
            cached_ts = self.candle_cache_time.get(cache_key, 0)

        # Fetch fresh base candles every 4s (spot tick updates overlay every ~1s)
        if cached_df is not None and (now - cached_ts) < 4.0:
            df = cached_df.copy()
            return self._apply_spot_calibration(df, symbol)

        info = SUPPORTED_ASSETS[symbol]
        df = None
        candle_src = None

        if self.source == "yahoo":
            df = self._fetch_yahoo_candles(info["yahoo"], timeframe, limit)
            candle_src = "Yahoo Finance"
        else:
            # Best real-time 1m/5m candle feed per asset
            if symbol == "BTCUSD":
                if info.get("coinbase"):
                    df = self._fetch_coinbase_candles(info["coinbase"], timeframe, limit)
                    candle_src = "Coinbase Spot"
                if (df is None or df.empty) and info.get("kraken"):
                    df = self._fetch_kraken_candles(info["kraken"], timeframe, limit)
                    candle_src = "Kraken Spot"
                if (df is None or df.empty) and info.get("binance"):
                    df = self._fetch_binance_candles(info["binance"], timeframe, limit)
                    candle_src = "Binance"
            elif symbol in ("EURUSD", "GBPUSD"):
                # Kraken provides true 5-decimal 1m/5m OHLC (unlike Yahoo 1m which is flat O=H=L=C)
                if info.get("kraken"):
                    df = self._fetch_kraken_candles(info["kraken"], timeframe, limit)
                    candle_src = "Kraken FX"
                if (df is None or df.empty) and timeframe != "1m":
                    df = self._fetch_yahoo_candles(info["yahoo"], timeframe, limit)
                    candle_src = "Yahoo Finance"
                if (df is None or df.empty) and info.get("binance"):
                    df = self._fetch_binance_candles(info["binance"], timeframe, limit)
                    candle_src = "Binance"
            else:
                # XAUUSD: PAXGUSDT gives clean 24/7 1m/5m candlestick structure,
                # which we align dynamically to Swissquote XAU/USD Spot.
                if info.get("binance"):
                    df = self._fetch_binance_candles(info["binance"], timeframe, limit)
                    candle_src = "Binance PAXG -> Spot Calibrated"
                if (df is None or df.empty) and info.get("kraken"):
                    df = self._fetch_kraken_candles(info["kraken"], timeframe, limit)
                    candle_src = "Kraken PAXG -> Spot Calibrated"
                if df is None or df.empty:
                    df = self._fetch_yahoo_candles(info["yahoo"], timeframe, limit)
                    candle_src = "Yahoo GC=F -> Spot Calibrated"

        if df is not None and not df.empty:
            with self._lock:
                self.candle_cache[cache_key] = df
                self.candle_cache_time[cache_key] = now
            return self._apply_spot_calibration(df.copy(), symbol, candle_src=candle_src)

        if cached_df is not None:
            return self._apply_spot_calibration(cached_df.copy(), symbol)

        return None

    def _apply_spot_calibration(self, df, symbol, candle_src=None):
        """
        Shifts the candle series smoothly to align with the real-time institutional
        Spot price + optional user Quotex calibration offset, and updates the forming candle.
        """
        if df is None or df.empty:
            return df

        raw_spot, spot_provider = self.get_raw_spot_price(symbol)
        offset = self.get_price_offset(symbol)

        last_candle_close = float(df["Close"].iloc[-1])
        basis = 0.0
        if raw_spot > 0:
            basis = raw_spot - last_candle_close
            # Guard against wild fallback outlier (>10% discrepancy)
            if abs(basis) > last_candle_close * 0.10:
                basis = 0.0

        total_shift = basis + offset
        if total_shift != 0.0:
            for col in ("Open", "High", "Low", "Close"):
                df[col] = df[col] + total_shift

        if raw_spot > 0:
            calibrated_spot = raw_spot + offset
            last_idx = df.index[-1]
            df.at[last_idx, "Close"] = calibrated_spot
            if calibrated_spot > df.at[last_idx, "High"]:
                df.at[last_idx, "High"] = calibrated_spot
            if calibrated_spot < df.at[last_idx, "Low"]:
                df.at[last_idx, "Low"] = calibrated_spot

        dec = SUPPORTED_ASSETS.get(symbol, {}).get("decimals", 2)
        prev_diag = self.last_diagnostics.get(symbol, {})
        self.last_diagnostics[symbol] = {
            "spot_provider": spot_provider,
            "candle_source": candle_src or prev_diag.get("candle_source", "Auto"),
            "raw_spot": round(raw_spot, dec) if raw_spot > 0 else round(last_candle_close, dec),
            "basis_shift": round(basis, dec),
            "quotex_offset": round(offset, dec),
            "final_price": round(float(df["Close"].iloc[-1]), dec),
        }
        return df

    # ------------------------------------------------------------------
    # Provider Fetchers
    # ------------------------------------------------------------------
    def _fetch_swissquote_spot(self, instrument):
        try:
            url = f"https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{instrument}"
            resp = self.session.get(url, timeout=3.0)
            if resp.status_code == 200:
                data = resp.json()
                if data and isinstance(data, list):
                    entry = data[0]
                    ts_ms = entry.get("ts", 0)
                    is_fresh = (time.time() * 1000 - ts_ms) < 180_000 if ts_ms else True
                    profiles = entry.get("spreadProfilePrices", [])
                    if profiles:
                        # Prefer tightest spread ('elite' -> 'prime' -> first)
                        chosen = profiles[-1]
                        for prof in profiles:
                            if prof.get("spreadProfile") == "elite":
                                chosen = prof
                                break
                        mid = (float(chosen["bid"]) + float(chosen["ask"])) / 2.0
                        return mid, is_fresh
        except Exception:
            pass
        return None, False

    def _fetch_tv_spot(self, market, ticker):
        try:
            url = f"https://scanner.tradingview.com/{market}/scan"
            payload = {
                "symbols": {"tickers": [ticker], "query": {"types": []}},
                "columns": ["close"],
            }
            resp = self.session.post(url, json=payload, timeout=3.0)
            if resp.status_code == 200:
                rows = resp.json().get("data", [])
                if rows and rows[0].get("d"):
                    return float(rows[0]["d"][0])
        except Exception:
            pass
        return None

    def _fetch_coinbase_ticker(self, product):
        try:
            url = f"https://api.exchange.coinbase.com/products/{product}/ticker"
            resp = self.session.get(url, timeout=3.0)
            if resp.status_code == 200:
                return float(resp.json()["price"])
        except Exception:
            pass
        return None

    def _fetch_kraken_ticker(self, pair):
        try:
            url = f"https://api.kraken.com/0/public/Ticker?pair={pair}"
            resp = self.session.get(url, timeout=3.0)
            if resp.status_code == 200:
                res = resp.json().get("result", {})
                if res:
                    first = next(iter(res.values()))
                    return float(first["c"][0])
        except Exception:
            pass
        return None

    def _fetch_binance_ticker(self, symbol):
        try:
            url = f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}"
            resp = self.session.get(url, timeout=3.0)
            if resp.status_code == 200:
                return float(resp.json()["price"])
        except Exception:
            pass
        return None

    def _fetch_yahoo_spot(self, yahoo_symbol):
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}?interval=1m&range=1d"
            resp = self.session.get(url, timeout=4.0)
            if resp.status_code == 200:
                meta = resp.json()["chart"]["result"][0]["meta"]
                p = meta.get("regularMarketPrice")
                if p:
                    return float(p)
        except Exception:
            pass
        return None

    def _fetch_binance_candles(self, binance_symbol, timeframe="1m", limit=80):
        try:
            tf_map = {"1m": "1m", "5m": "5m", "15m": "15m"}
            interval = tf_map.get(timeframe, "1m")
            url = f"https://api.binance.com/api/v3/klines?symbol={binance_symbol}&interval={interval}&limit={limit}"
            resp = self.session.get(url, timeout=4.0)
            if resp.status_code == 200:
                data = resp.json()
                records = [
                    {
                        "Datetime": pd.to_datetime(row[0], unit="ms", utc=True),
                        "Open": float(row[1]),
                        "High": float(row[2]),
                        "Low": float(row[3]),
                        "Close": float(row[4]),
                        "Volume": float(row[5]),
                    }
                    for row in data
                ]
                return pd.DataFrame(records).set_index("Datetime")
        except Exception:
            pass
        return None

    def _fetch_kraken_candles(self, pair, timeframe="1m", limit=80):
        try:
            tf_map = {"1m": 1, "5m": 5, "15m": 15}
            interval = tf_map.get(timeframe, 1)
            url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval={interval}"
            resp = self.session.get(url, timeout=4.5)
            if resp.status_code == 200:
                payload = resp.json()
                if not payload.get("error") and payload.get("result"):
                    rows = [v for k, v in payload["result"].items() if k != "last"][0]
                    rows = rows[-limit:]
                    records = [
                        {
                            "Datetime": pd.to_datetime(int(row[0]), unit="s", utc=True),
                            "Open": float(row[1]),
                            "High": float(row[2]),
                            "Low": float(row[3]),
                            "Close": float(row[4]),
                            "Volume": float(row[6]),
                        }
                        for row in rows
                    ]
                    return pd.DataFrame(records).set_index("Datetime")
        except Exception:
            pass
        return None

    def _fetch_coinbase_candles(self, product, timeframe="1m", limit=80):
        try:
            tf_map = {"1m": 60, "5m": 300, "15m": 900}
            granularity = tf_map.get(timeframe, 60)
            url = f"https://api.exchange.coinbase.com/products/{product}/candles?granularity={granularity}"
            resp = self.session.get(url, timeout=4.0)
            if resp.status_code == 200:
                rows = resp.json()
                # Coinbase format: [time, low, high, open, close, volume], newest first
                rows = sorted(rows, key=lambda x: x[0])[-limit:]
                records = [
                    {
                        "Datetime": pd.to_datetime(int(row[0]), unit="s", utc=True),
                        "Open": float(row[3]),
                        "High": float(row[2]),
                        "Low": float(row[1]),
                        "Close": float(row[4]),
                        "Volume": float(row[5]),
                    }
                    for row in rows
                ]
                return pd.DataFrame(records).set_index("Datetime")
        except Exception:
            pass
        return None

    def _fetch_yahoo_candles(self, yahoo_symbol, timeframe="1m", limit=80):
        try:
            rng = "1d" if timeframe == "1m" else "5d"
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}?interval={timeframe}&range={rng}"
            resp = self.session.get(url, timeout=5.0)
            if resp.status_code == 200:
                res = resp.json()["chart"]["result"][0]
                ts = res["timestamp"]
                q = res["indicators"]["quote"][0]
                df = pd.DataFrame(
                    {
                        "Datetime": pd.to_datetime(ts, unit="s", utc=True),
                        "Open": q["open"],
                        "High": q["high"],
                        "Low": q["low"],
                        "Close": q["close"],
                        "Volume": q["volume"],
                    }
                ).set_index("Datetime").dropna(subset=["Open", "High", "Low", "Close"])
                return df.tail(limit)
        except Exception:
            pass
        return None


# Backwards compatibility alias
GoldDataFeed = MarketDataFeed
