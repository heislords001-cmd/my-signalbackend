"""Scanner improvement pack (2026-12-28): feed sanitation, heartbeat during rating,
fresh-rating reuse, cooldown seeding, newest suspension window, true outcome close
time, scan rejection stats. Run: python test_improvements.py"""
from __future__ import annotations

import tempfile
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

import scanner_core as sc
import strategies as S
import worker
import yahoofeed
from config import Rules
from localstore import LocalStore
from test_scanner import BASE, FakeFeed, setup as scan_setup
from test_strategies import to_h1


def test_feed_sanitation():
    now = pd.Timestamp.now(tz="UTC").floor("5min")
    idx = pd.date_range(end=now, periods=10, freq="5min").tz_localize(None)
    c = np.linspace(1.10, 1.11, 10)
    df = pd.DataFrame({"Open": c, "High": c + 0.001, "Low": c - 0.001, "Close": c}, index=idx)
    df.iloc[3] = [1.10, 1.09, 1.08, 1.105]        # high below close: corrupt
    df.iloc[5] = [0.0, 0.0, 0.0, 0.0]             # zero row: corrupt
    dup = df.iloc[[7]].copy(); dup.iloc[0] = [1.2, 1.201, 1.199, 1.2]
    df = pd.concat([df, dup]).sample(frac=1.0, random_state=1)   # shuffled + duplicate timestamp
    yahoofeed.yf.download = lambda *a, **k: df
    out = yahoofeed.YahooFeed().candles("EURUSD", "M5", 50)
    assert out.index.is_monotonic_increasing and not out.index.duplicated().any()
    assert (out[["open", "high", "low", "close"]] > 0).all().all()
    assert (out["high"] >= out[["open", "close"]].max(axis=1)).all()
    assert out.loc[idx[7].tz_localize("UTC"), "close"] == 1.2    # duplicate: last copy wins


def test_heartbeat_during_rating_and_scan_stats():
    s = scan_setup()
    beats = {"n": 0}
    s.rate_all(Rules(), heartbeat=lambda: beats.__setitem__("n", beats["n"] + 1))
    assert beats["n"] >= 1
    for k in s.ratings:
        s.ratings[k]["ok"] = True
        s.gate.state[f"{k[0]}|{k[1]}|{k[2]}"] = {"streak": 1, "suspended": False}
    sg = S.trend_pullback(BASE, S.htf_trend(to_h1(BASE), BASE.index, 60, 5))
    t = [x for x in sg.index[len(sg) // 3:] if x.weekday() < 5 and 7 <= x.hour < 16][0]
    s.feed.end = t + pd.Timedelta(minutes=4)
    out = s.scan((t + pd.Timedelta(minutes=5, seconds=2)).to_pydatetime(), Rules())
    assert len(out) == 1
    st = s.last_scan_stats
    assert st["checked"] >= 1 and st["triggers"] >= 1 and st["published"] == 1, st


def test_outcome_closed_at_is_hit_candle():
    s = scan_setup()
    df = BASE.iloc[:3000]
    s.feed.end = df.index[-1]
    t = df.index[-100]
    entry = float(df.close.iloc[-100])
    up = {"id": 1, "symbol": "EURUSD", "timeframe": "M5", "side": "buy",
          "bar_time": t.isoformat(), "entry": entry, "sl": entry - 0.01, "tp1": entry + 1e-6}
    got = s.outcomes([up], df.index[-1].to_pydatetime())[0]
    hit = pd.Timestamp(got["closed_at"])
    assert t < hit <= df.index[-1] + pd.Timedelta(minutes=5)
    assert hit != df.index[-1] + pd.Timedelta(minutes=5) or got["outcome"] == "tp"


def test_live_closed_newest_window():
    db = worker.Db("https://x.supabase.co", "k")
    seen = {}
    def fake_get(table, query):
        seen["query"] = query
        return [{"result_r": 3}, {"result_r": 2}, {"result_r": 1}]   # desc from Supabase
    db._get = fake_get
    rows = db.live_closed()
    assert "order=closed_at.desc" in seen["query"]
    assert [r["result_r"] for r in rows] == [1, 2, 3]               # back to oldest-first


def test_cycle_reuses_fresh_ratings_and_seeds_cooldown():
    scanner = scan_setup()
    store = LocalStore(tempfile.mkdtemp())
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    if now.weekday() >= 5:
        now -= timedelta(days=now.weekday() - 4)
    saved = [{"symbol": "EURUSD", "timeframe": "M5", "strategy": name, "enabled": True,
              "trades": 50, "win_rate": 0.6, "pf": 1.4, "expectancy": 0.2, "max_dd": 2.0,
              "test_pf": 1.3, "test_n": 30, "updated_at": now.isoformat()}
             for name in S.SIGNAL_FUNCS]
    store.save_stats(saved)
    scanner.feed.end = BASE.index[600]
    state: dict = {}
    def boom(*a, **k):
        raise AssertionError("rate_all must not run when saved rating is fresh")
    scanner.rate_all = boom
    wait = worker.cycle(store, scanner, now, True, state)
    assert isinstance(wait, int) and scanner.ratings and state.get("cooldown_seeded")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("all improvement tests passed")
