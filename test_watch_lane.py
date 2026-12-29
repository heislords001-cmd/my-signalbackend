"""Untested watch lane (Emmanuel, 2026-12-28): raw setups publish marked approved=False
under dedupe + own caps, same session rules, news never blocks, approved takes precedence.
Run: python test_watch_lane.py"""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

import signal_gate as g
import strategies as S
from config import MAX_WATCH_PER_DAY, Rules
from test_scanner import BASE, setup
from test_strategies import to_h1


def trigger():
    sg = S.trend_pullback(BASE, S.htf_trend(to_h1(BASE), BASE.index, 60, 5))
    return [x for x in sg.index[len(sg) // 3:] if x.weekday() < 5 and 7 <= x.hour < 16][0]


def scanner_at_trigger(approved_names=()):
    s = setup()
    s.rate_all(Rules())
    for k in s.ratings:
        ok = k[2] in approved_names
        s.ratings[k]["ok"] = ok
        s.gate.state[f"{k[0]}|{k[1]}|{k[2]}"] = {"streak": 1 if ok else 0, "suspended": False}
    t = trigger()
    s.feed.end = t + pd.Timedelta(minutes=4)
    return s, (t + pd.Timedelta(minutes=5, seconds=2)).to_pydatetime()


def test_watch_publishes_marked_and_deduped():
    s, at = scanner_at_trigger()                      # nothing approved
    out = s.scan(at, Rules())                         # watch on by default
    assert out and all(x["approved"] is False and x["source"] == "watch" for x in out), out
    assert len(out) == 1, out                         # economic dedupe: same move once
    assert s.last_scan_stats["published_watch"] == 1
    assert s.last_scan_stats["published_approved"] == 0
    # watch off: nothing approved, nothing sent (old behaviour)
    s2, at2 = scanner_at_trigger()
    assert s2.scan(at2, Rules(), watch=False) == []


def test_approved_takes_precedence_no_watch_duplicate():
    s, at = scanner_at_trigger(approved_names={"trend_pullback"})
    out = s.scan(at, Rules())
    approved = [x for x in out if x["approved"]]
    watch = [x for x in out if not x["approved"]]
    assert len(approved) == 1 and approved[0]["source"] == "approved", out
    assert not [x for x in watch if x["symbol"] == approved[0]["symbol"] and x["side"] == approved[0]["side"]], out


def test_watch_caps_session_and_news_never_blocks():
    s, at = scanner_at_trigger()
    assert s.scan(at, Rules(), context={"watch_today": MAX_WATCH_PER_DAY}) == []   # daily cap
    s, at = scanner_at_trigger()
    side = s.scan(at, Rules())[0]["side"]
    s, at = scanner_at_trigger()
    opposite = "sell" if side == "buy" else "buy"
    ctx = {"open_watch": [{"symbol": "EURUSD", "side": opposite}]}
    assert s.scan(at, Rules(), context=ctx) == []                                  # 1 open per pair
    s, at = scanner_at_trigger()
    assert s.scan(at + timedelta(hours=14), Rules()) == []                         # outside 07:00-21:00 UTC
    s, at = scanner_at_trigger()
    news = [{"currency": "USD", "impact": "High", "title": "CPI",
             "event_time": at.isoformat()}]
    out = s.scan(at, Rules(), context={"news_events": news})                       # news never blocks watch
    assert out and all(x["approved"] is False for x in out), out
    assert "news" not in s.last_scan_stats["blocked"], s.last_scan_stats
    s, at = scanner_at_trigger(approved_names={"trend_pullback"})
    out = s.scan(at, Rules(), context={"news_events": news})                       # nor approved
    assert any(x["approved"] for x in out), out


def test_watch_cap_reason_counts_separately():
    cand = {"symbol": "EURUSD", "side": "buy", "timeframe": "M5", "strategy": "trend_pullback"}
    assert g.watch_cap_reason(cand, [], MAX_WATCH_PER_DAY) is not None
    assert g.watch_cap_reason(cand, [], MAX_WATCH_PER_DAY - 1) is None
    assert g.watch_cap_reason(cand, [{"symbol": "EURUSD", "side": "buy"}], 0) is not None
    three_usd_short = [{"symbol": x, "side": "buy"} for x in ("GBPUSD", "AUDUSD", "XAUUSD")]
    assert g.watch_cap_reason(cand, three_usd_short, 0) is not None                # USD direction cap
    # approved caps are a separate counter: watch volume never blocks approved
    assert g.cap_reason(cand, [], 0) is None


if __name__ == "__main__":
    for n, fn in list(globals().items()):
        if n.startswith("test_"):
            fn()
            print("ok", n)
    print("all watch lane tests passed")
