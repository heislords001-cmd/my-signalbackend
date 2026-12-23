"""The scanner's strategies. Each one receives closed candles of the entry timeframe plus the higher-timeframe
trend and returns EVERY signal as a table (one row per signal candle). A signal on candle i only uses data up to
candle i, so the same code can be backtested and run live."""
from __future__ import annotations

import numpy as np
import pandas as pd

from strategy import adx, atr, ema

TF_MIN = {"M5": 5, "M15": 15, "H1": 60, "H4": 240, "D1": 1440}
# entry timeframe -> (higher timeframe that must agree, candles a signal stays valid, max candles to hold the trade)
TIMEFRAMES = {"M5": ("H1", 3, 48), "M15": ("H4", 3, 32), "H1": ("D1", 2, 24)}
SCALP_TIMEFRAMES = {"M5": ("H1", 3, 48)}  # used when scalp_mode = True for higher frequency
MIN_RISK_ATR, MAX_RISK_ATR = 0.6, 2.5      # stop distance bounds; MIN is now configurable via Rules.min_risk_atr
TP1_R, TP2_R = 1.5, 3.0                    # targets as multiples of the risk


def htf_trend(htf: pd.DataFrame, ltf_index: pd.DatetimeIndex, htf_min: int, ltf_min: int, adx_min: float = 25.0) -> pd.Series:
    """+1 up, -1 down, 0 none, on the entry-timeframe index. A higher candle only counts after it has CLOSED."""
    if len(htf) == 0:
        return pd.Series(0, index=ltf_index)
    c = htf["close"]
    f, s, a = ema(c, 50), ema(c, 200), adx(htf)
    t = pd.Series(0, index=htf.index)
    t[(c > s) & (f > s) & (a >= adx_min)] = 1
    t[(c < s) & (f < s) & (a >= adx_min)] = -1
    t.iloc[:230] = 0                                            # EMA 200 needs history before it means anything
    t.index = t.index + pd.Timedelta(minutes=htf_min)
    decide = ltf_index + pd.Timedelta(minutes=ltf_min)          # we decide when the entry candle closes
    known = t.reindex(t.index.union(decide)).ffill().reindex(decide).fillna(0).astype(int)
    return pd.Series(known.values, index=ltf_index)


def _pack(df, a, buy, sell, sl_buy, sl_sell) -> pd.DataFrame:
    c = df["close"]
    buy, sell = buy & ~sell, sell & ~buy
    side = pd.Series(0, index=df.index)
    side[buy], side[sell] = 1, -1
    sl = pd.Series(np.nan, index=df.index)
    sl[buy], sl[sell] = sl_buy[buy], sl_sell[sell]
    risk = (c - sl).abs().clip(lower=MIN_RISK_ATR * a)
    ok = (side != 0) & (risk <= MAX_RISK_ATR * a) & (np.arange(len(df)) >= 250)   # skip the indicator warm-up
    out = pd.DataFrame({"side": side, "entry": c, "sl": c - side * risk, "tp1": c + side * TP1_R * risk,
                        "tp2": c + side * TP2_R * risk, "atr": a})
    return out[ok]


def trend_pullback(df: pd.DataFrame, trend: pd.Series) -> pd.DataFrame:
    """Higher timeframe trend is up/down; price pulls back to EMA 50 and a candle closes back in the trend direction."""
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    f, a = ema(c, 50), atr(df)
    lo2, hi2 = np.minimum(l, l.shift()), np.maximum(h, h.shift())
    buy = (trend == 1) & (lo2 <= f + 0.25 * a) & (c > f) & (c > o)
    sell = (trend == -1) & (hi2 >= f - 0.25 * a) & (c < f) & (c < o)
    return _pack(df, a, buy, sell, lo2 - 0.25 * a, hi2 + 0.25 * a)


def structure_retest(df: pd.DataFrame, trend: pd.Series, k: int = 3, window: int = 12) -> pd.DataFrame:
    """Market structure: price breaks the last swing high (low), comes back to retest that level and holds it.
    A swing is only known k candles after it formed, so nothing here looks into the future."""
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    a, n = atr(df), len(df)
    pos = np.arange(n)

    def swing(s: pd.Series, top: bool) -> pd.Series:
        ext = s.rolling(2 * k + 1, center=True).max() if top else s.rolling(2 * k + 1, center=True).min()
        return s.where(s == ext).shift(k).ffill()

    def since(event: pd.Series) -> pd.Series:
        return pd.Series(pos - pd.Series(np.where(event, pos, np.nan), index=df.index).ffill().values, index=df.index)

    sh, sw = swing(h, True).shift(), swing(l, False).shift()          # levels known BEFORE this candle
    up, dn = (c > sh) & (c.shift() <= sh), (c < sw) & (c.shift() >= sw)
    up_lvl, dn_lvl = sh.where(up).ffill(), sw.where(dn).ffill()
    buy = (since(up) >= 2) & (since(up) <= window) & (l <= up_lvl + 0.3 * a) & (c > up_lvl) & (c > o) & (trend == 1)
    sell = (since(dn) >= 2) & (since(dn) <= window) & (h >= dn_lvl - 0.3 * a) & (c < dn_lvl) & (c < o) & (trend == -1)
    return _pack(df, a, buy, sell, np.minimum(l, l.shift()) - 0.2 * a, np.maximum(h, h.shift()) + 0.2 * a)



def ema_cross_scalp(df: pd.DataFrame, trend: pd.Series) -> pd.DataFrame:
    """Fast EMA 9 crosses above/below slow EMA 21, with the HTF trend agreeing.
    Much faster signals than pullback — fires on momentum continuation, not just retracements.
    Requires ADX > 18 (trend has direction) but does NOT need a full pullback to EMA50.
    """
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    fast, slow, a = ema(c, 9), ema(c, 21), atr(df)
    strong = adx(df) > 18          # entry-timeframe trend strength, as the docstring always claimed
    # cross: fast crosses above slow (buy) or below (sell)
    cross_up   = (fast > slow) & (fast.shift() <= slow.shift())
    cross_down = (fast < slow) & (fast.shift() >= slow.shift())
    # trend agreement: HTF must agree, neutral is not enough for an approved signal
    buy  = cross_up   & (trend == 1) & strong & (c > o)   # bullish candle on the cross
    sell = cross_down & (trend == -1) & strong & (c < o)   # bearish candle on the cross
    # stop: 1 ATR on the other side of the slow EMA
    sl_buy  = slow - 0.5 * a
    sl_sell = slow + 0.5 * a
    return _pack(df, a, buy, sell, sl_buy, sl_sell)



def fvg_retrace(df: pd.DataFrame, trend: pd.Series) -> pd.DataFrame:
    """Fair value gap. A three-candle gap (a bullish gap is when a candle's low is above the high two candles before it,
    a bearish gap is the mirror) that price later returns into. Trades only with the trend. Gaps expire after 30 bars
    and are dropped once price closes through them. Only uses candles that have already closed (no look-ahead)."""
    a = atr(df)
    n = len(df)
    H, L, C, O, A = (df["high"].values, df["low"].values, df["close"].values, df["open"].values, a.values)
    T = trend.values
    buy = np.zeros(n, bool); sell = np.zeros(n, bool)
    sl_b = C - A; sl_s = C + A
    bulls, bears = [], []                       # each gap: [created_bar, bottom, top]
    for t in range(2, n):
        # 1. signals on bar t, using only gaps made BEFORE bar t
        bulls = [g for g in bulls if t - g[0] <= 30 and C[t] >= g[1]]
        bears = [g for g in bears if t - g[0] <= 30 and C[t] <= g[2]]
        if T[t] == 1 and C[t] > O[t] and bulls:
            g = bulls[-1]
            if L[t] <= g[2] and C[t] >= g[1]:
                buy[t] = True; sl_b[t] = g[1] - 0.25 * A[t]
        if T[t] == -1 and C[t] < O[t] and bears:
            g = bears[-1]
            if H[t] >= g[1] and C[t] <= g[2]:
                sell[t] = True; sl_s[t] = g[2] + 0.25 * A[t]
        # 2. then record any new gap formed by candles t-2 and t
        if L[t] > H[t - 2]:
            bulls.append([t, H[t - 2], L[t]])
        if H[t] < L[t - 2]:
            bears.append([t, H[t], L[t - 2]])
    return _pack(df, a, pd.Series(buy, index=df.index), pd.Series(sell, index=df.index),
                 pd.Series(sl_b, index=df.index), pd.Series(sl_s, index=df.index))

def confluence(df: pd.DataFrame, trend: pd.Series) -> pd.DataFrame:
    """Two or more of the four strategies fire on the same side within three candles.
    The stop comes from the most recent of them. Tested like every other strategy: it only trades if it passes the test."""
    base = {k: f(df, trend) for k, f in SIGNAL_FUNCS.items() if k != "confluence"}
    n = len(df)
    pos = {ts: i for i, ts in enumerate(df.index)}
    buy_by = [set() for _ in range(n)]
    sell_by = [set() for _ in range(n)]
    slb = np.full(n, np.nan); sls = np.full(n, np.nan)
    last_b = [-1] * n; last_s = [-1] * n
    for name, out in base.items():
        for ts, row in out.iterrows():
            i = pos.get(ts)
            if i is None:
                continue
            for j in range(i, min(n, i + 3)):          # counts on its own candle and the next two
                if row["side"] == 1:
                    buy_by[j].add(name)
                    if i > last_b[j]: last_b[j] = i; slb[j] = row["sl"]
                elif row["side"] == -1:
                    sell_by[j].add(name)
                    if i > last_s[j]: last_s[j] = i; sls[j] = row["sl"]
    buy = np.array([len(x) >= 2 for x in buy_by])
    sell = np.array([len(x) >= 2 for x in sell_by])
    a = atr(df)
    return _pack(df, a, pd.Series(buy, index=df.index), pd.Series(sell, index=df.index),
                 pd.Series(slb, index=df.index), pd.Series(sls, index=df.index))


def momentum_breakout(df: pd.DataFrame, trend: pd.Series) -> pd.DataFrame:
    """Enters on the breakout candle itself: a strong candle that closes beyond the last 20 candles' high (buy) or low (sell),
    in the trend's direction. No waiting for a pullback. Stop just beyond the breakout candle. Only uses closed candles."""
    a = atr(df)
    hi20 = df["high"].shift(1).rolling(20).max()
    lo20 = df["low"].shift(1).rolling(20).min()
    body = (df["close"] - df["open"]).abs()
    strong = body >= 0.6 * a
    buy = ((trend == 1) & (df["close"] > hi20) & (df["close"] > df["open"]) & strong).fillna(False)
    sell = ((trend == -1) & (df["close"] < lo20) & (df["close"] < df["open"]) & strong).fillna(False)
    sl_b = df["low"] - 0.25 * a
    sl_s = df["high"] + 0.25 * a
    return _pack(df, a, buy, sell, sl_b, sl_s)


# confluence is not publishable on its own: it only boosts the agreement score of a base signal (signal_gate.dedupe)
SIGNAL_FUNCS = {"trend_pullback": trend_pullback, "structure_retest": structure_retest, "ema_cross_scalp": ema_cross_scalp, "fvg_retrace": fvg_retrace, "momentum_breakout": momentum_breakout}
NAMES = {"trend_pullback": "Trend pullback", "structure_retest": "Structure retest", "ema_cross_scalp": "EMA cross scalp", "fvg_retrace": "Fair value gap", "confluence": "Confluence (2+ agree)", "momentum_breakout": "Momentum breakout (no pullback)"}
