"""Historical win-rate checker. Run: python backtest.py"""
import math
from strategy import download, add_signals

PAYOUT = 0.85                 # Quotex payout (apne asset ka asli % dalein)
MODES = ["original", "momentum"]
EXPIRY_CANDLES = [1, 2, 3]    # 1 candle = 5 min -> 5, 10, 15 min expiry


def wilson(w, n, z=1.96):
    if n == 0:
        return 0, 0
    p = w / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - m) / d, (c + m) / d


def evaluate(df, mode, n, payout=PAYOUT):
    d = add_signals(df, mode)
    entry = d["Open"].shift(-1)        # signal candle band hone ke baad next open par entry
    exit_ = d["Close"].shift(-n)       # n candles baad expiry
    t = d[(d["signal"] != 0) & exit_.notna() & entry.notna()]
    pnl = t["signal"] * (exit_[t.index] - entry[t.index])
    wins, losses = int((pnl > 0).sum()), int((pnl < 0).sum())
    trades = wins + losses
    wr = wins / trades if trades else 0
    lo, hi = wilson(wins, trades)
    be = 1 / (1 + payout)
    exp = (wins * payout - losses) / trades if trades else 0
    return dict(mode=mode, expiry=n * 5, trades=trades, wr=wr, lo=lo, hi=hi,
                be=be, exp=exp)


def main():
    print("Data download ho raha hai (Yahoo 5m data sirf ~60 din tak deta hai)...")
    df = download(period="60d")
    if df is None:
        print("Data nahi mila. Internet check karein.")
        return
    print(f"{len(df)} candles | {df.index[0]} -> {df.index[-1]} | payout {PAYOUT:.0%}\n")
    print(f"{'mode':<10}{'exp':>6}{'trades':>8}{'winrate':>9}{'95% range':>16}{'breakeven':>11}{'per $1':>9}")
    for mode in MODES:
        for n in EXPIRY_CANDLES:
            r = evaluate(df, mode, n)
            verdict = "EDGE?" if r["lo"] > r["be"] else "no proof"
            print(f"{r['mode']:<10}{r['expiry']:>5}m{r['trades']:>8}{r['wr']:>9.1%}"
                  f"{r['lo']:>9.1%}-{r['hi']:<6.1%}{r['be']:>11.1%}{r['exp']:>+9.3f}  {verdict}")
    print("\nSamjhein: 'EDGE?' tabhi likhta hai jab 95% range ki lower limit breakeven se upar ho.")
    print("Kam trades = natija bharosay ka nahi. Backtest future ki guarantee nahi.")


if __name__ == "__main__":
    main()