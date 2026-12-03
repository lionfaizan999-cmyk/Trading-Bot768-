"""
Multi-Indicator Technical Analysis & Regime-Aware Confluence Engine for Quotex.
Combines Trend-Pullback Snapback (EMA 8/21/50 + ADX) and Confirmed Band Reversals
(Bollinger Bands + RSI 7/14 + Stochastic + MACD + Candle Price Action).
"""
import numpy as np
import pandas as pd

INTERVAL = "5m"


def calculate_rsi(series, period=14):
    delta = series.diff()
    up = delta.clip(lower=0)
    down = -delta.clip(upper=0)
    roll_up = up.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    roll_down = down.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = roll_up / (roll_down + 1e-12)
    return 100.0 - (100.0 / (1.0 + rs))


def calculate_bollinger_bands(series, period=20, std_dev=2.0):
    sma = series.rolling(window=period).mean()
    std = series.rolling(window=period).std()
    upper = sma + (std * std_dev)
    lower = sma - (std * std_dev)
    return upper, sma, lower


def calculate_stochastic(df, period=14, smooth_k=3, smooth_d=3):
    low_min = df["Low"].rolling(window=period).min()
    high_max = df["High"].rolling(window=period).max()
    k_fast = 100.0 * ((df["Close"] - low_min) / (high_max - low_min + 1e-12))
    k = k_fast.rolling(window=smooth_k).mean()
    d = k.rolling(window=smooth_d).mean()
    return k, d


def calculate_macd(series, fast=12, slow=26, signal=9):
    ema_fast = series.ewm(span=fast, adjust=False).mean()
    ema_slow = series.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def calculate_adx(df, period=14):
    h, l, c = df["High"], df["Low"], df["Close"]
    up_move = h.diff()
    down_move = -l.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    tr = pd.concat(
        [h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1
    ).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / (atr + 1e-12)
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / (atr + 1e-12)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di + 1e-12)
    adx = dx.ewm(alpha=1 / period, adjust=False).mean()
    return adx, atr


def _prepare_indicators(df):
    d = df.copy()
    close = d["Close"]
    d["ema_8"] = close.ewm(span=8, adjust=False).mean()
    d["ema_9"] = close.ewm(span=9, adjust=False).mean()
    d["ema_21"] = close.ewm(span=21, adjust=False).mean()
    d["ema_50"] = close.ewm(span=50, adjust=False).mean()
    d["rsi7"] = calculate_rsi(close, period=7)
    d["rsi"] = calculate_rsi(close, period=14)
    d["bb_upper"], d["bb_mid"], d["bb_lower"] = calculate_bollinger_bands(close, period=20, std_dev=2.0)
    d["stoch_k"], d["stoch_d"] = calculate_stochastic(d, period=14, smooth_k=3, smooth_d=3)
    d["macd"], d["macd_sig"], d["macd_hist"] = calculate_macd(close)
    d["adx"], d["atr"] = calculate_adx(d, period=14)
    return d


def _score_candle_index(d, idx):
    """Computes aligned CALL/PUT scores and explanations for candle at integer index `idx`."""
    curr = d.iloc[idx]
    prev = d.iloc[idx - 1]
    ema21_prev3 = float(d["ema_21"].iloc[max(0, idx - 3)])

    c_close = float(curr["Close"])
    c_open = float(curr["Open"])
    c_high = float(curr["High"])
    c_low = float(curr["Low"])
    p_close = float(prev["Close"])
    p_open = float(prev["Open"])

    ema8 = float(curr["ema_8"])
    ema21 = float(curr["ema_21"])
    ema50 = float(curr["ema_50"])
    rsi7 = float(curr["rsi7"])
    p_rsi7 = float(prev["rsi7"])
    rsi14 = float(curr["rsi"])
    sk = float(curr["stoch_k"])
    sd = float(curr["stoch_d"])
    p_sk = float(prev["stoch_k"])
    p_sd = float(prev["stoch_d"])
    bb_u = float(curr["bb_upper"])
    bb_l = float(curr["bb_lower"])
    p_bb_u = float(prev["bb_upper"])
    p_bb_l = float(prev["bb_lower"])
    adx_val = float(curr["adx"])
    atr = float(curr["atr"])
    m_val = float(curr["macd"])
    m_sig = float(curr["macd_sig"])
    m_hist = float(curr["macd_hist"])
    p_m_hist = float(prev["macd_hist"])

    rng = c_high - c_low
    body = abs(c_close - c_open)
    close_pos = (c_close - c_low) / (rng + 1e-12)
    lower_wick = min(c_open, c_close) - c_low
    upper_wick = c_high - max(c_open, c_close)

    is_green = c_close > c_open
    is_red = c_close < c_open
    p_green = p_close > p_open
    p_red = p_close < p_open

    call_score = 0
    put_score = 0
    call_reasons = []
    put_reasons = []

    if atr <= 0 or rng < atr * 0.15:
        return 0, 0, ["Low-volatility / flat candle filtered out"]

    bull_trend = (ema8 > ema21 > ema50) and (ema21 > ema21_prev3)
    bear_trend = (ema8 < ema21 < ema50) and (ema21 < ema21_prev3)
    mild_bull = (ema8 > ema21) and (c_close > ema21)
    mild_bear = (ema8 < ema21) and (c_close < ema21)

    # --- 1. Dominant Regime: Trend Pullback & Snapback ---
    if bull_trend and adx_val >= 16:
        call_score += 25
        call_reasons.append(f"Uptrend EMA 8>21>50 (ADX {adx_val:.1f})")
        if (c_low <= ema8 or p_red) and is_green and c_close > ema8:
            call_score += 25
            call_reasons.append("Bullish pullback snapback above EMA 8")
        if close_pos >= 0.58 and body >= atr * 0.20:
            call_score += 12
            call_reasons.append("Strong bullish candle close")
        if 42 <= rsi14 <= 68 and rsi7 > p_rsi7:
            call_score += 10
            call_reasons.append(f"Healthy RSI momentum ({rsi14:.1f})")
        if (sk > sd) or (sk < 50 and sk > p_sk):
            call_score += 10
            call_reasons.append("Stochastic bullish alignment")
        if m_val > m_sig or m_hist > p_m_hist:
            call_score += 8
            call_reasons.append("MACD momentum accelerating UP")
        if rsi14 > 72 or (c_high >= bb_u and body > atr * 1.8):
            call_score -= 20
            call_reasons.append("Overextended candle warning (-20)")

    elif bear_trend and adx_val >= 16:
        put_score += 25
        put_reasons.append(f"Downtrend EMA 8<21<50 (ADX {adx_val:.1f})")
        if (c_high >= ema8 or p_green) and is_red and c_close < ema8:
            put_score += 25
            put_reasons.append("Bearish pullback rejection below EMA 8")
        if close_pos <= 0.42 and body >= atr * 0.20:
            put_score += 12
            put_reasons.append("Strong bearish candle close")
        if 32 <= rsi14 <= 58 and rsi7 < p_rsi7:
            put_score += 10
            put_reasons.append(f"Healthy bearish RSI ({rsi14:.1f})")
        if (sk < sd) or (sk > 50 and sk < p_sk):
            put_score += 10
            put_reasons.append("Stochastic bearish alignment")
        if m_val < m_sig or m_hist < p_m_hist:
            put_score += 8
            put_reasons.append("MACD momentum accelerating DOWN")
        if rsi14 < 28 or (c_low <= bb_l and body > atr * 1.8):
            put_score -= 20
            put_reasons.append("Overextended candle warning (-20)")

    # --- 2. Strict Range / Exhaustion Confirmed Reversal ---
    if (
        not bear_trend
        and adx_val < 20
        and (float(prev["Low"]) <= p_bb_l or p_rsi7 <= 25)
        and is_green
        and c_close > p_close
        and close_pos >= 0.65
        and lower_wick >= body * 0.30
    ):
        rev_score = 74
        if sk > sd or sk > p_sk:
            rev_score += 6
        if m_hist > p_m_hist:
            rev_score += 4
        if rev_score > call_score:
            call_score = rev_score
            call_reasons = [
                "Confirmed Bollinger/RSI oversold bounce",
                f"Bullish rejection candle close (RSI7 {rsi7:.1f})",
                f"Low-ADX range regime (ADX {adx_val:.1f})",
            ]

    if (
        not bull_trend
        and adx_val < 20
        and (float(prev["High"]) >= p_bb_u or p_rsi7 >= 75)
        and is_red
        and c_close < p_close
        and close_pos <= 0.35
        and upper_wick >= body * 0.30
    ):
        rev_score = 74
        if sk < sd or sk < p_sk:
            rev_score += 6
        if m_hist < p_m_hist:
            rev_score += 4
        if rev_score > put_score:
            put_score = rev_score
            put_reasons = [
                "Confirmed Bollinger/RSI overbought rejection",
                f"Bearish rejection candle close (RSI7 {rsi7:.1f})",
                f"Low-ADX range regime (ADX {adx_val:.1f})",
            ]

    # --- 3. Mild Trend Stochastic Cross Confirmation ---
    if mild_bull and sk > sd and p_sk <= p_sd and sk < 55 and is_green and close_pos >= 0.55:
        cross_score = 70 if rsi14 < 64 else 58
        if cross_score > call_score:
            call_score = cross_score
            call_reasons.append(f"Bullish Stochastic crossover ({sk:.1f}) above EMA 21")

    if mild_bear and sk < sd and p_sk >= p_sd and sk > 45 and is_red and close_pos <= 0.45:
        cross_score = 70 if rsi14 > 36 else 58
        if cross_score > put_score:
            put_score = cross_score
            put_reasons.append(f"Bearish Stochastic crossover ({sk:.1f}) below EMA 21")

    call_score = int(min(max(call_score, 0), 98))
    put_score = int(min(max(put_score, 0), 98))

    if call_score >= put_score:
        reasons = call_reasons or ["Monitoring trend & indicator confluence"]
    else:
        reasons = put_reasons or ["Monitoring trend & indicator confluence"]

    return call_score, put_score, reasons


def analyze_market(df, min_confidence=72, use_closed_candle=False):
    """
    Analyzes candlestick data and computes regime-aware indicator confluence.
    When `use_closed_candle=True`, scores the most recently completed candle (`iloc[-2]`)
    while reporting the current live price (`iloc[-1]`) for exact candle-open entry timing.
    """
    min_rows = 56 if use_closed_candle else 55
    if df is None or len(df) < min_rows:
        return {
            "signal": "WAIT",
            "confidence": 0,
            "call_score": 0,
            "put_score": 0,
            "price": 0.0,
            "time": "",
            "candle_key": "",
            "indicators": {},
            "reasons": ["Insufficient candle data (need 55+ bars)"],
        }

    d = _prepare_indicators(df)
    eval_idx = len(d) - 2 if use_closed_candle else len(d) - 1
    eval_row = d.iloc[eval_idx]
    live_price = float(d["Close"].iloc[-1])

    call_score, put_score, reasons = _score_candle_index(d, eval_idx)

    signal = "WAIT"
    if call_score >= min_confidence and call_score > put_score:
        signal = "CALL"
        confidence = call_score
    elif put_score >= min_confidence and put_score > call_score:
        signal = "PUT"
        confidence = put_score
    else:
        confidence = max(call_score, put_score)

    dec = 5 if live_price < 15 else (2 if live_price < 10000 else 1)

    return {
        "signal": signal,
        "confidence": int(confidence),
        "call_score": call_score,
        "put_score": put_score,
        "price": round(live_price, dec),
        "decimals": dec,
        "time": str(d.index[-1]),
        "candle_key": str(d.index[eval_idx]),
        "indicators": {
            "rsi": round(float(eval_row["rsi"]), 2),
            "adx": round(float(eval_row["adx"]), 1),
            "ema_9": round(float(eval_row["ema_9"]), dec),
            "ema_21": round(float(eval_row["ema_21"]), dec),
            "ema_50": round(float(eval_row["ema_50"]), dec),
            "stoch_k": round(float(eval_row["stoch_k"]), 2),
            "stoch_d": round(float(eval_row["stoch_d"]), 2),
            "macd": round(float(eval_row["macd"]), 5 if live_price < 15 else 3),
            "macd_sig": round(float(eval_row["macd_sig"]), 5 if live_price < 15 else 3),
            "bb_upper": round(float(eval_row["bb_upper"]), dec),
            "bb_lower": round(float(eval_row["bb_lower"]), dec),
            "bb_mid": round(float(eval_row["bb_mid"]), dec),
        },
        "reasons": reasons,
    }


def download(symbol="XAUUSD", timeframe="5m", period=None, limit=500):
    """Helper used by backtest.py and bot.py to download historical candles."""
    from data_feed import MarketDataFeed

    feed = MarketDataFeed(default_source="auto")
    return feed.get_candles(symbol=symbol, timeframe=timeframe, limit=limit)


def add_signals(df, mode="momentum", min_confidence=72):
    """Vectorized/loop wrapper used by backtest.py and bot.py."""
    d = _prepare_indicators(df)
    signals = [0] * len(d)
    thresh = min_confidence if mode != "original" else 75
    for i in range(55, len(d)):
        cs, ps, _ = _score_candle_index(d, i)
        if cs >= thresh and cs > ps:
            signals[i] = 1
        elif ps >= thresh and ps > cs:
            signals[i] = -1
    d["signal"] = signals
    return d
