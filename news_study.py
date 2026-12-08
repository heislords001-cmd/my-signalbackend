"""
Studies how gold (XAUUSD) moved after past USD high-impact releases.
Reads the recorded calendar (news_events table), works out whether each actual figure beat or missed the forecast,
and measures gold's move over the next 15 and 60 minutes. Writes data/news_study.json.

This is research only. It never trades. A pattern must hold across many releases before it becomes a signal.
Hypothesis tested: a figure above forecast (stronger USD) tends to push gold down, and a figure below pushes it up.
"""
import os
import re
import json
import logging
from datetime import timedelta
import requests

log = logging.getLogger("news-study")
OUT = "data/news_study.json"
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")


def parse_num(s):
    """'180K' -> 180000, '1.2M' -> 1200000, '-6K' -> -6000, '4.1%' -> 4.1. None if it cannot be read."""
    if s is None:
        return None
    t = str(s).strip().replace(",", "")
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*([KMB%]?)$", t, re.I)
    if not m:
        return None
    v = float(m.group(1))
    mult = {"K": 1e3, "M": 1e6, "B": 1e9, "%": 1.0, "": 1.0}[m.group(2).upper()]
    return v * mult


def surprise(actual, forecast):
    """+1 if the figure beat forecast, -1 if it missed, 0 if equal, None if either is unreadable."""
    a, f = parse_num(actual), parse_num(forecast)
    if a is None or f is None:
        return None
    return (a > f) - (a < f)


def move_after(df, when, minutes):
    """Percent move of gold from the last candle before the release to the candle `minutes` later."""
    before = df[df.index <= when]
    after = df[df.index >= when + timedelta(minutes=minutes)]
    if before.empty or after.empty:
        return None
    p0 = float(before["close"].iloc[-1])
    p1 = float(after["close"].iloc[0])
    return (p1 - p0) / p0 * 100


def study(events, df) -> dict:
    rows = []
    for e in events:
        sign = surprise(e.get("actual"), e.get("forecast"))
        if sign is None or sign == 0:
            continue
        when = e["event_time"]
        m15, m60 = move_after(df, when, 15), move_after(df, when, 60)
        if m60 is None:
            continue
        expected = -sign                      # stronger USD should push gold down
        rows.append({"title": e["title"], "time": str(when), "surprise": sign,
                     "move_15m_pct": round(m15, 3) if m15 is not None else None,
                     "move_60m_pct": round(m60, 3),
                     "hit": (m60 > 0) == (expected > 0)})
    hits = sum(r["hit"] for r in rows)
    return {
        "releases": len(rows),
        "hit_rate_pct": round(100 * hits / len(rows), 1) if rows else None,
        "avg_move_60m_pct": round(sum(r["move_60m_pct"] for r in rows) / len(rows), 3) if rows else None,
        "note": "Research only. A small sample proves nothing. Look for a hit rate well above 50% over many releases.",
        "rows": rows,
    }


def fetch_events() -> list:
    r = requests.get(f"{SUPABASE_URL}/rest/v1/news_events?currency=eq.USD&impact=eq.High&actual=not.is.null&select=title,event_time,forecast,actual&order=event_time.asc",
                     headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}, timeout=30)
    r.raise_for_status()
    rows = r.json()
    for x in rows:
        import pandas as pd
        x["event_time"] = pd.Timestamp(x["event_time"]).tz_convert("UTC") if pd_has_tz(x["event_time"]) else pd.Timestamp(x["event_time"], tz="UTC")
    return rows


def pd_has_tz(s: str) -> bool:
    return s.endswith("Z") or "+" in s[10:]


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    from yahoofeed import YahooFeed
    events = fetch_events()
    df = YahooFeed().candles("XAUUSD", "M15", 4000)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    result = study(events, df)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, default=str)
    log.info("studied %d releases, hit rate %s%%", result["releases"], result["hit_rate_pct"])


if __name__ == "__main__":
    main()
