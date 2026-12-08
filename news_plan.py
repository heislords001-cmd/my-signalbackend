"""
Builds a pre-release PLAN for an upcoming USD high-impact event: for each affected pair, the current technical bias,
the expected direction if the actual figure beats the forecast, the direction if it misses, the key levels,
and when trading opens again. This is a plan, not an entry. It writes public/signals/news_plan.json for the website.
"""
import json
import os
import logging
from datetime import timedelta
import pandas as pd

log = logging.getLogger("news-plan")
OUT = "public/signals/news_plan.json"
WINDOW_MIN = 20
# how each pair reacts to a stronger USD: pairs that quote USD fall, pairs that start with USD rise
PAIRS = {
    "XAUUSD": "quote",   # gold
    "EURUSD": "quote",
    "GBPUSD": "quote",
    "AUDUSD": "quote",
    "NZDUSD": "quote",
    "USDJPY": "base",
    "USDCHF": "base",
    "USDCAD": "base",
}


def trend_bias(h1: pd.DataFrame) -> str:
    c = h1["close"]
    if len(c) < 200:
        return "NEUTRAL"
    f = c.ewm(span=50, adjust=False).mean()
    s = c.ewm(span=200, adjust=False).mean()
    if c.iloc[-1] > s.iloc[-1] and f.iloc[-1] > s.iloc[-1]:
        return "UP"
    if c.iloc[-1] < s.iloc[-1] and f.iloc[-1] < s.iloc[-1]:
        return "DOWN"
    return "NEUTRAL"


def key_levels(m15: pd.DataFrame) -> dict:
    recent = m15.tail(96)           # about one day of 15-minute candles
    return {"resistance": round(float(recent["high"].max()), 5), "support": round(float(recent["low"].min()), 5)}


def scenario(kind: str, beat: bool) -> str:
    """Expected direction for a pair when USD beats (stronger) or misses (weaker)."""
    if kind == "quote":
        return "DOWN" if beat else "UP"
    return "UP" if beat else "DOWN"


def build_plan(event: dict, candles: dict) -> dict:
    """candles: {pair: {'H1': df, 'M15': df}} with a datetime index and open/high/low/close columns."""
    when = pd.Timestamp(event["time"])
    when = when.tz_convert("UTC") if when.tzinfo else when.tz_localize("UTC")
    rows = []
    for pair, kind in PAIRS.items():
        frames = candles.get(pair)
        if not frames or frames.get("H1") is None or frames.get("M15") is None:
            rows.append({"pair": pair, "note": "no price data for this pair right now"})
            continue
        lv = key_levels(frames["M15"])
        rows.append({
            "pair": pair,
            "technical_bias": trend_bias(frames["H1"]),
            "if_beats_forecast": scenario(kind, True),
            "if_misses_forecast": scenario(kind, False),
            "resistance": lv["resistance"],
            "support": lv["support"],
        })
    return {
        "event": event.get("title"),
        "release_time_utc": when.isoformat(),
        "no_trade_until_utc": (when + timedelta(minutes=WINDOW_MIN)).isoformat(),
        "forecast": event.get("forecast"),
        "previous": event.get("previous"),
        "pairs": rows,
        "disclaimer": "A plan from current price structure and the forecast, not an entry. Direction after a release is often different from the first guess. Trading is blocked during the 20-minute news window.",
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    from yahoofeed import YahooFeed
    feed = YahooFeed()
    event = json.loads(os.getenv("NEWS_EVENT_JSON", "{}"))
    if not event.get("time"):
        log.info("no upcoming event supplied, nothing to plan")
        return
    candles = {p: {"H1": feed.candles(p, "H1", 400), "M15": feed.candles(p, "M15", 400)} for p in PAIRS}
    plan = build_plan(event, candles)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2)
    log.info("plan written for %s", plan["event"])


if __name__ == "__main__":
    main()
