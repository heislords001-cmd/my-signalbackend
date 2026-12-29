"""Signal delivery plan (Emmanuel, 2026-12-29): every dropped signal carries its
expected pullback (backtest MAE), invalidation, breakeven, partials, hold times.
Run: python test_delivery.py"""
from __future__ import annotations

import numpy as np
import pandas as pd

import backtest
from delivery import build_delivery
from test_watch_lane import scanner_at_trigger
from config import Rules

A = np.array
RATING = {"n": 154, "mae_med_r": 1.0, "mae_p75_r": 1.3, "mae_win_med_r": 0.42, "mae_win_p75_r": 0.78,
          "hold_med_bars": 9, "hold_p75_bars": 21}


def test_mae_measured_not_invented():
    # buy 1.00, stop 0.90 (risk 0.10), TP 1.15: dips to 0.94 first (0.6R adverse), then TP
    res = backtest.resolve_detail(1, 1.0, 0.9, 1.15, A([1.02, 1.2]), A([0.94, 0.99]), A([0.98, 1.15]), 10)
    assert res[0] == "tp" and abs(res[3] - 0.6) < 1e-9, res
    # sell mirror: spikes to 1.05 first (0.5R adverse), then TP
    res = backtest.resolve_detail(-1, 1.0, 1.1, 0.85, A([1.05, 1.0]), A([0.98, 0.8]), A([1.0, 0.85]), 10)
    assert res[0] == "tp" and abs(res[3] - 0.5) < 1e-9, res
    # stopped out: MAE is the full 1R
    res = backtest.resolve_detail(1, 1.0, 0.9, 1.15, A([1.02]), A([0.85]), A([0.9]), 10)
    assert res[0] == "sl" and res[3] >= 1.0, res


def test_rate_carries_delivery_profile():
    idx = pd.date_range("2026-01-01", periods=400, freq="5min", tz="UTC")
    df = pd.DataFrame({"open": 1.0, "high": 1.01, "low": 0.99, "close": 1.0}, index=idx)
    sigs = pd.DataFrame({"side": 1, "entry": 1.0, "sl": 0.99, "tp1": 1.015, "tp2": 1.03, "atr": 0.01},
                        index=idx[::40])
    res = backtest.rate(sigs, df, 48)
    assert res["n"] > 0 and res["mae_med_r"] is not None and res["hold_med_bars"] is not None, res


def test_delivery_plan_buy_and_sell():
    d = build_delivery(side="buy", entry=0.65159, sl=0.65151, tp1=0.65171, tp2=0.65184,
                       rating=RATING, tf_minutes=5, valid_bars=3, max_hold_min=240,
                       agreement="H1 agrees · H4 conflicts", news="USD CPI", confluence=2)
    pb = d["pullback"]
    assert pb["sample_trades"] == 154 and pb["mae_med_r"] == 0.42
    assert pb["zone"][0] < pb["zone"][1] < 0.65159          # pullback zone below entry for a buy
    assert pb["zone"][0] > 0.65151                          # never at/past invalidation
    assert d["invalidation"] == 0.65151 and d["entry_type"] == "market"
    assert d["breakeven"]["price"] == round(0.65159 + 0.00008, 5)
    assert [p["close_pct"] for p in d["partials"]] == [50, 50]
    assert d["hold"] == {"median_min": 45, "p75_min": 105, "max_min": 240}
    assert d["validity_min"] == 15 and d["confluence"] == 2 and d["news_nearby"] == "USD CPI"
    s = build_delivery(side="sell", entry=3620.0, sl=3625.0, tp1=3612.5, tp2=3605.0,
                       rating=RATING, tf_minutes=5, valid_bars=3, max_hold_min=240,
                       agreement=None, news=None)
    assert s["pullback"]["zone"][0] > 3620.0                # sell pullback zone above entry
    assert s["breakeven"]["price"] == 3615.0


def test_delivery_without_measured_mae_is_honest():
    d = build_delivery(side="buy", entry=1.1, sl=1.09, tp1=1.115, tp2=1.13,
                       rating={"n": 0}, tf_minutes=15, valid_bars=3, max_hold_min=480,
                       agreement=None, news=None)
    assert d["pullback"] is None                            # no invented pullback
    assert d["hold"]["median_min"] is None and d["hold"]["max_min"] == 480


def test_scan_publishes_delivery_both_lanes():
    s, at = scanner_at_trigger(approved_names={"trend_pullback"})
    out = s.scan(at, Rules())
    assert out, "expected a signal at the fixture trigger"
    for x in out:
        d = x["delivery"]
        assert d["entry_type"] == "market" and d["invalidation"] == x["sl"], x
        assert d["partials"][0]["price"] == x["tp1"] and d["confluence"] >= 1, x
        if d["pullback"]:
            assert d["pullback"]["sample_trades"] > 0
            lo, hi = d["pullback"]["zone"]
            assert lo <= hi


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
    print("all delivery tests pass")
