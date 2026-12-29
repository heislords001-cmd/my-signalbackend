"""Delivery plan for one signal: how the trade is expected to behave after entry.

Every number comes from the combo's own backtest trades (backtest.rate): the
maximum adverse excursion (MAE, how far price typically pulled back against the
trade before it resolved) and how many candles trades typically took. Nothing
here is invented: when a combo has no measured MAE yet (ratings loaded from an
older database), the pullback fields are null and the plan says so.

Emmanuel, 2026-12-29: every dropped signal carries its delivery details, like
the pullback to expect on that trade itself. Quality-first: the plan never
loosens a gate, it only tells the trader what to expect and when to act.
"""
from __future__ import annotations


def _round(x: float, ref: float) -> float:
    return round(float(x), 5 if ref < 50 else 3)


def build_delivery(*, side: str, entry: float, sl: float, tp1: float, tp2: float,
                   rating: dict, tf_minutes: int, valid_bars: int, max_hold_min: int,
                   agreement: str | None, news: str | None, confluence: int = 1) -> dict:
    """One signal's delivery plan, stored as JSON on the signal row (delivery column).

    Pullback zone: where price typically retraces to after entry, from the median
    to the 75th percentile MAE of this combo's backtest trades, in price terms.
    It doubles as the limit/add zone for anyone who missed the market entry, and
    it is clamped inside the stop so it never reads as 'add beyond invalidation'.
    """
    sgn = 1 if side == "buy" else -1
    risk = abs(entry - sl)
    # Pullback zone from WINNING trades' MAE: overall MAE median sits near 1R because
    # stop-outs count in full, which would put the "expected pullback" at the stop.
    # What a trader needs is how far a trade that works typically pulls back first.
    mae_med = rating.get("mae_win_med_r")
    mae_p75 = rating.get("mae_win_p75_r")
    mae_win = rating.get("mae_win_med_r")
    sample = int(rating.get("n") or 0)
    pullback = None
    if risk > 0 and mae_med is not None and mae_p75 is not None and sample > 0:
        near = entry - sgn * float(mae_med) * risk          # typical pullback depth
        far = entry - sgn * float(mae_p75) * risk           # deeper pullback, 1 in 4 trades go this far
        floor = sl + sgn * 0.1 * risk                       # never suggest adding at/past invalidation
        far = max(far, floor) if sgn == 1 else min(far, floor)
        lo, hi = sorted((_round(near, entry), _round(far, entry)))
        pullback = {
            "mae_med_r": round(float(mae_med), 3),
            "mae_p75_r": round(float(mae_p75), 3),
            "mae_win_med_r": round(float(mae_win), 3) if mae_win is not None else None,
            "zone": [lo, hi],
            "sample_trades": sample,
            "mae_all_med_r": round(float(rating["mae_med_r"]), 3) if rating.get("mae_med_r") is not None else None,
            "source": f"winning-trade MAE from {sample} backtest trades of this combo",
        }
    hold_med = rating.get("hold_med_bars")
    hold_p75 = rating.get("hold_p75_bars")
    return {
        "v": 1,
        "entry_type": "market",
        "confluence": int(confluence),
        "htf_agreement": agreement,
        "news_nearby": news,                     # info only, news never blocks (2026-12-29)
        "pullback": pullback,
        "invalidation": _round(sl, entry),
        "breakeven": {"trigger_r": 1.0, "price": _round(entry + sgn * risk, entry),
                      "action": "at +1R or TP1, move stop to entry"},
        "partials": [
            {"label": "TP1", "price": _round(tp1, entry),
             "r": round(abs(tp1 - entry) / risk, 2) if risk else None, "close_pct": 50},
            {"label": "TP2", "price": _round(tp2, entry),
             "r": round(abs(tp2 - entry) / risk, 2) if risk else None, "close_pct": 50},
        ],
        "hold": {
            "median_min": int(hold_med * tf_minutes) if hold_med else None,
            "p75_min": int(hold_p75 * tf_minutes) if hold_p75 else None,
            "max_min": int(max_hold_min),
        },
        "validity_min": int(valid_bars * tf_minutes),
    }
