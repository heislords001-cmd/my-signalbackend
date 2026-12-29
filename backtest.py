"""Backtester. Replays a strategy's signals over history and measures what it would have done.
Pessimistic on purpose: if stop and target are both touched in one candle, it counts as a loss, and every trade pays a cost."""
from __future__ import annotations

import numpy as np
import pandas as pd

from config import RATING_MIN_TEST_TRADES, RATING_OVERALL_PF, RATING_TEST_PF, RATING_TRAIN_PF

COST_ATR = 0.1   # assumed spread + slippage per trade, as a share of ATR
MIN_MONTHS = 3   # a strategy must have traded across at least this many months to be approved


def resolve_detail(side: int, entry: float, sl: float, tp: float, hi, lo, cl, max_hold: int):
    """Walk the candles AFTER the signal. Returns (outcome, r, candles, mae_r) or None
    while still undecided. mae_r is the maximum adverse excursion in R: how far price
    pulled back against the trade before it resolved (the exit candle counts in full,
    pessimistic like the stop-first rule). This is the measured pullback a trader
    should expect on this kind of trade, not a guess."""
    risk = abs(entry - sl)
    rr = abs(tp - entry) / risk
    hi, lo, cl = hi[:max_hold], lo[:max_hold], cl[:max_hold]
    mae = 0.0
    for j in range(len(hi)):
        adverse = (entry - lo[j]) if side == 1 else (hi[j] - entry)
        mae = max(mae, adverse / risk)
        sl_hit = lo[j] <= sl if side == 1 else hi[j] >= sl
        tp_hit = hi[j] >= tp if side == 1 else lo[j] <= tp
        if sl_hit:
            return "sl", -1.0, j + 1, mae
        if tp_hit:
            return "tp", rr, j + 1, mae
    if len(hi) < max_hold or len(hi) == 0:
        return None
    return "expired", float((cl[-1] - entry) * side / risk), len(hi), mae


def resolve(side: int, entry: float, sl: float, tp: float, hi, lo, cl, max_hold: int):
    """Walk the candles AFTER the signal. Returns (outcome, r, candles) or None while still undecided."""
    res = resolve_detail(side, entry, sl, tp, hi, lo, cl, max_hold)
    return res[:3] if res else None


def simulate(df: pd.DataFrame, sigs: pd.DataFrame, max_hold: int, cost_atr: float = COST_ATR) -> pd.DataFrame:
    """One trade at a time per combo. Returns r (in units of risk, after cost) indexed by signal time."""
    hi, lo, cl = df["high"].values, df["low"].values, df["close"].values
    busy, rows = -1, []
    for i, s in zip(df.index.get_indexer(sigs.index), sigs.itertuples()):
        if i <= busy:
            continue
        res = resolve_detail(int(s.side), s.entry, s.sl, s.tp1, hi[i + 1:], lo[i + 1:], cl[i + 1:], max_hold)
        if res is None:
            continue
        outcome, r, bars, mae_r = res
        busy = i + bars
        rows.append((df.index[i], r - cost_atr * s.atr / abs(s.entry - s.sl), outcome, mae_r, bars))
    return pd.DataFrame(rows, columns=["time", "r", "outcome", "mae_r", "bars"]).set_index("time")


def stats(r: pd.Series) -> dict:
    n = len(r)
    if n == 0:
        return {"n": 0, "win_rate": 0.0, "pf": 0.0, "expectancy": 0.0, "max_dd": 0.0}
    win, loss = r[r > 0].sum(), -r[r < 0].sum()
    eq = r.cumsum()
    return {"n": n, "win_rate": float((r > 0).mean()), "pf": float(min(99.0, win / loss)) if loss > 0 else 99.0,
            "expectancy": float(r.mean()), "max_dd": float((eq.cummax() - eq).max())}


def rate(sigs: pd.DataFrame, df: pd.DataFrame, max_hold: int, min_test: int = RATING_MIN_TEST_TRADES) -> dict:
    """Judge a strategy on data it was NOT tuned on: the first 70% is the trial, the last 30% is the exam. Both must pass."""
    trades = simulate(df, sigs, max_hold) if len(sigs) else pd.DataFrame(columns=["r", "outcome", "mae_r", "bars"])
    allst = stats(trades["r"])
    if allst["n"] == 0:
        return {**allst, "train_pf": 0.0, "test_pf": 0.0, "test_n": 0, "ok": False, "grade": None,
                "mae_med_r": None, "mae_p75_r": None, "mae_win_med_r": None, "mae_win_p75_r": None,
                "hold_med_bars": None, "hold_p75_bars": None}
    # delivery profile from the same trades: expected pullback (MAE) and hold time.
    # Winners' MAE is the pullback a winning trade typically survives first.
    wins = trades.loc[trades["r"] > 0, "mae_r"]
    delivery = {
        "mae_med_r": float(trades["mae_r"].median()),
        "mae_p75_r": float(trades["mae_r"].quantile(0.75)),
        "mae_win_med_r": float(wins.median()) if len(wins) else None,
        "mae_win_p75_r": float(wins.quantile(0.75)) if len(wins) else None,
        "hold_med_bars": float(trades["bars"].median()),
        "hold_p75_bars": float(trades["bars"].quantile(0.75)),
    }
    cut = df.index[int(len(df) * 0.7)]
    tr, te = stats(trades.loc[trades.index < cut, "r"]), stats(trades.loc[trades.index >= cut, "r"])
    # rating bar lives in config (moderate loosening 2026-12-28); whole history must also be profitable
    # stability: it must make money in at least half of the months it traded (and at least 3 months), not just in one stretch
    idx = trades.index.tz_localize(None) if getattr(trades.index, "tz", None) is not None else trades.index
    monthly = trades["r"].groupby(idx.to_period("M")).sum()
    stable = len(monthly) >= MIN_MONTHS and (monthly > 0).mean() >= 0.5
    ok = (te["n"] >= min_test and tr["pf"] >= RATING_TRAIN_PF and te["pf"] >= RATING_TEST_PF
          and allst["pf"] >= RATING_OVERALL_PF and te["expectancy"] > 0 and stable)
    # grade A = passed a stricter exam (Premium), B = passed the basic exam, None = not approved
    grade = ("A" if te["pf"] >= 1.5 and te["n"] >= 25 and tr["pf"] >= 1.3 else "B") if ok else None
    return {**allst, **delivery, "train_pf": tr["pf"], "test_pf": te["pf"], "test_n": te["n"], "ok": bool(ok), "grade": grade}
