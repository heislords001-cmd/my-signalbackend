"""Signal quality gate: probation, suspension, caps, dedupe, session filter; news info only.
Run: python3 test_signal_gate.py"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import signal_gate as g
from strategies import TF_MIN

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)   # Wednesday, inside session


def cand(sym="EURUSD", side="buy", tf="M5", strat="trend_pullback", pf=1.4, bar="2026-12-23T12:00:00+00:00"):
    return {"symbol": sym, "side": side, "timeframe": tf, "strategy": strat, "pf": pf,
            "bar_time": bar, "agreement": "H1 agrees", "agree_count": 1, "approved": True}


def test_probation_clears_on_one_pass():
    gate = g.Gate()
    gate.record_rating("EURUSD", "H1", "trend_pullback", True, NOW)
    assert gate.status("EURUSD", "H1", "trend_pullback", True) == "approved"   # 1 pass, Emmanuel 2026-12-28
    assert gate.publishable("EURUSD", "H1", "trend_pullback", True)
    gate.record_rating("EURUSD", "H1", "trend_pullback", False, NOW)   # same UTC day: re-rating cannot move the streak
    assert gate.publishable("EURUSD", "H1", "trend_pullback", True)
    gate.record_rating("EURUSD", "H1", "trend_pullback", False, NOW + timedelta(days=1))   # next day fail resets
    assert not gate.publishable("EURUSD", "H1", "trend_pullback", True)
    assert gate.status("EURUSD", "H1", "trend_pullback", False) == "failed"


def test_suspension_and_repass():
    gate = g.Gate()
    for _ in range(2):
        gate.record_rating("XAUUSD", "M15", "fvg_retrace", True, NOW)
    assert gate.publishable("XAUUSD", "M15", "fvg_retrace", True)
    e = gate.record_live("XAUUSD", "M15", "fvg_retrace", [-1.0] * 6 + [1.5] * 4, NOW)  # PF 1.0, net 0: fine
    assert not e["suspended"]
    e = gate.record_live("XAUUSD", "M15", "fvg_retrace", [-1.0] * 8 + [1.5] * 2, NOW, total=10)  # PF 0.375: suspend
    assert e["suspended"] and gate.status("XAUUSD", "M15", "fvg_retrace", True) == "suspended"
    gate.record_rating("XAUUSD", "M15", "fvg_retrace", True, NOW + timedelta(days=1))   # re-pass clears suspension
    assert gate.status("XAUUSD", "M15", "fvg_retrace", True) == "approved"   # 1 pass clears probation
    assert gate.publishable("XAUUSD", "M15", "fvg_retrace", True)
    e = gate.record_live("XAUUSD", "M15", "fvg_retrace", [-1.0] * 8 + [1.5] * 2, NOW, total=10)
    assert not e["suspended"]      # same old window, no new closed signal: re-pass stands
    # net below -5R suspends even with fewer, bigger wins in the window
    e = gate.record_live("XAUUSD", "M15", "fvg_retrace", [-1.0] * 9 + [3.0], NOW, total=11)
    assert e["suspended"]


def test_usd_direction():
    assert g.usd_direction("EURUSD", "buy") == -1
    assert g.usd_direction("EURUSD", "sell") == 1
    assert g.usd_direction("USDJPY", "buy") == 1
    assert g.usd_direction("USDJPY", "sell") == -1
    assert g.usd_direction("XAUUSD", "buy") == -1      # gold buy counts as USD short
    assert g.usd_direction("XAUUSD", "sell") == 1


def test_portfolio_caps():
    assert g.cap_reason(cand(), [], 9) is None                           # under daily cap
    assert g.cap_reason(cand(), [], 10) is not None                      # daily cap (Emmanuel 2026-12-29: 10/day ceiling)
    assert g.cap_reason(cand(), [], 4) is None
    assert g.cap_reason(cand(), [cand()], 0) is not None                 # same pair already open
    assert g.cap_reason(cand(side="sell"), [cand()], 0) is not None      # opposite side blocked
    two_usd_short = [cand("GBPUSD", "buy"), cand("XAUUSD", "buy")]       # both short USD
    assert g.cap_reason(cand("AUDUSD", "buy"), two_usd_short, 0) is not None
    assert g.cap_reason(cand("USDJPY", "buy"), two_usd_short, 0) is None  # long USD is the other way


def test_dedupe_same_move_highest_rated_wins():
    a = cand(strat="trend_pullback", pf=1.3)
    b = cand(strat="ema_cross_scalp", pf=1.6)
    kept, reasons = g.dedupe([a, b], [], TF_MIN)
    assert len(kept) == 1 and kept[0]["strategy"] == "ema_cross_scalp"
    assert "2 strategies agree" in kept[0]["agreement"] and reasons
    # a different pair or opposite side is not a duplicate
    kept, _ = g.dedupe([cand(), cand("GBPUSD"), cand(side="sell")], [], TF_MIN)
    assert len(kept) == 3
    # already published this move by another strategy: skipped
    recent = [cand(strat="fvg_retrace")]
    kept, reasons = g.dedupe([cand(strat="trend_pullback")], recent, TF_MIN)
    assert kept == [] and reasons
    # outside the 3-bar window it may publish
    kept, _ = g.dedupe([cand(bar="2026-12-23T12:20:00+00:00")], recent, TF_MIN)
    assert len(kept) == 1


def test_session_and_news():
    assert g.in_session(datetime(2026, 12, 23, 7, 0, tzinfo=timezone.utc))
    assert g.in_session(datetime(2026, 12, 23, 16, 59, tzinfo=timezone.utc))
    assert g.in_session(datetime(2026, 12, 23, 20, 59, tzinfo=timezone.utc))   # evening widening to 21:00 UTC
    assert not g.in_session(datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc))
    assert not g.in_session(datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc))
    assert not g.in_session(datetime(2026, 12, 23, 21, 30, tzinfo=timezone.utc))   # rollover
    events = [{"currency": "USD", "impact": "High", "title": "Core PCE",
               "event_time": "2026-12-23T13:30:00+00:00"},
              {"currency": "EUR", "impact": "Medium", "title": "German data",
               "event_time": "2026-12-23T12:05:00+00:00"}]
    at = lambda h, m: datetime(2026, 12, 23, h, m, tzinfo=timezone.utc)
    assert g.news_nearby("EURUSD", at(13, 5), events) == "Core PCE"       # 25 min before
    assert g.news_nearby("XAUUSD", at(13, 40), events) == "Core PCE"      # gold follows USD news
    assert g.news_nearby("EURUSD", at(13, 46), events) is None            # 16 min after: clear
    assert g.news_nearby("EURUSD", at(12, 0), events) is None             # medium impact ignored
    assert g.news_nearby("GBPUSD", at(12, 0), events) is None


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
    print("all signal gate tests passed")
