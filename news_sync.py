"""
Pulls the economic calendar (free public feed) and stores high and medium impact events in Supabase.
Run every 15 minutes by GitHub Actions. Stores the actual figure once the release is out, so news signals can be tested later.
It never trades. It only records the calendar.
"""
import os
import re
import json
import logging
import requests

log = logging.getLogger("news-sync")
FEED = os.getenv("NEWS_FEED_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")
KEEP = {"High", "Medium"}


def make_id(row: dict) -> str:
    base = f"{row.get('date','')}|{row.get('country','')}|{row.get('title','')}"
    return re.sub(r"[^A-Za-z0-9|:+.\-]", "_", base)[:200]


def parse(rows: list) -> list[dict]:
    out = []
    for r in rows:
        if str(r.get("impact", "")) not in KEEP:
            continue
        if not r.get("date"):
            continue
        out.append({
            "id": make_id(r),
            "title": str(r.get("title", ""))[:120],
            "currency": str(r.get("country", ""))[:5],
            "impact": str(r.get("impact", "")),
            "event_time": r["date"],
            "forecast": r.get("forecast") or None,
            "previous": r.get("previous") or None,
            "actual": r.get("actual") or None,
        })
    return out


def store(events: list[dict]) -> int:
    if not events:
        return 0
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/news_events?on_conflict=id",
        headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
                 "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates,return=minimal"},
        data=json.dumps(events), timeout=30,
    )
    resp.raise_for_status()
    return len(events)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        rows = requests.get(FEED, timeout=30).json()
    except Exception as exc:
        log.warning("calendar not fetched: %s (nothing changed)", exc)
        return
    events = parse(rows if isinstance(rows, list) else [])
    log.info("stored %d events", store(events))


if __name__ == "__main__":
    main()
