"""Signal quality gate: probation, live suspension, portfolio caps, economic dedupe, session filter.
News is info only (Emmanuel, 2026-12-29): it never blocks, delays or caps a signal.

Pure logic, no network. worker.py persists the gate state as JSON in the existing settings table
(data.signal_gate) online, or data/gate_state.json locally, so no schema change is needed.
A combination publishes as approved after passing the backtest rating once (PROBATION_PASSES,
set to 1 by Emmanuel on 2026-12-28), and it is suspended after 10 live closed approved signals
with PF below 0.8 or net below -5R, until a later rating run passes it again. Rating is recorded
at most once per UTC day per combination, so restarts cannot farm streaks.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from config import (MAX_APPROVED_PER_DAY, MAX_OPEN_PER_PAIR, MAX_OPEN_USD_SAME_DIRECTION,
                    MAX_WATCH_OPEN_PER_PAIR, MAX_WATCH_OPEN_USD_SAME_DIRECTION, MAX_WATCH_PER_DAY,
                    NEWS_INFO_AFTER_MIN, NEWS_INFO_BEFORE_MIN, PROBATION_PASSES, SIGNAL_SESSION_END_UTC,
                    SIGNAL_SESSION_START_UTC, SUSPEND_NET_R, SUSPEND_PF, SUSPEND_TRADES)

# currencies each pair exposes; gold moves with USD news too
PAIR_CURRENCIES = {
    "EURUSD": ("EUR", "USD"), "USDCHF": ("USD", "CHF"), "USDCAD": ("USD", "CAD"),
    "USDJPY": ("USD", "JPY"), "AUDUSD": ("AUD", "USD"), "GBPUSD": ("GBP", "USD"),
    "NZDUSD": ("NZD", "USD"), "XAUUSD": ("XAU", "USD"),
}


def key(symbol: str, timeframe: str, strategy: str) -> str:
    return f"{symbol}|{timeframe}|{strategy}"


def usd_direction(symbol: str, side: str) -> int:
    """+1 long USD, -1 short USD, 0 no USD leg. Buying EURUSD or XAUUSD is short USD;
    buying USDJPY is long USD."""
    if symbol.startswith("USD"):
        return 1 if side == "buy" else -1
    if symbol.endswith("USD"):
        return -1 if side == "buy" else 1
    return 0


def in_session(now: datetime) -> bool:
    """Approved signals only publish in liquid hours. Rollover (21:00-22:00 UTC) is outside this."""
    return SIGNAL_SESSION_START_UTC <= now.hour < SIGNAL_SESSION_END_UTC


def news_nearby(symbol: str, now: datetime, events: list[dict]) -> str | None:
    """Name of a high-impact event near this pair right now, or None. INFO ONLY:
    the caller logs it and publishes anyway; news never blocks a signal.
    Events come from the news_events table (news_sync.py): currency, impact, event_time, title."""
    currencies = PAIR_CURRENCIES.get(symbol, ())
    for e in events or []:
        if str(e.get("impact", "")).lower() != "high":
            continue
        cur = str(e.get("currency", "")).upper()
        if cur not in currencies and not (symbol == "XAUUSD" and cur == "USD"):
            continue
        try:
            at = datetime.fromisoformat(str(e["event_time"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=now.tzinfo)
        if at - timedelta(minutes=NEWS_INFO_BEFORE_MIN) <= now <= at + timedelta(minutes=NEWS_INFO_AFTER_MIN):
            return str(e.get("title") or f"{cur} high-impact news")
    return None


class Gate:
    """Probation and suspension state per (symbol, timeframe, strategy)."""

    def __init__(self, state: dict | None = None):
        self.state: dict[str, dict] = dict(state or {})

    def to_json(self) -> dict:
        return self.state

    def _entry(self, k: str) -> dict:
        return self.state.setdefault(k, {"streak": 0, "suspended": False, "suspended_at": None,
                                         "live_n": 0, "live_pf": None, "live_net_r": None})

    def record_rating(self, symbol: str, timeframe: str, strategy: str, passed: bool, now: datetime) -> dict:
        """One rating run result. PROBATION_PASSES passes clear probation. A pass after suspension
        clears the suspension and counts as a probation pass. Only the first rating of a UTC day
        counts: a same-day re-rating (for example after a restart) leaves the streak untouched."""
        e = self._entry(key(symbol, timeframe, strategy))
        last = e.get("last_rated_at")
        if last:
            try:
                last_day = datetime.fromisoformat(str(last).replace("Z", "+00:00")).date()
            except ValueError:
                last_day = None
            if last_day is not None and last_day == now.date():
                return e
        if passed:
            if e["suspended"]:
                e["suspended"] = False
                e["suspended_at"] = None
                e["streak"] = 1
            else:
                e["streak"] = int(e.get("streak") or 0) + 1
        else:
            e["streak"] = 0
        e["last_rated_at"] = now.isoformat()
        return e

    def record_live(self, symbol: str, timeframe: str, strategy: str, closed_r: list[float], now: datetime, total: int | None = None) -> dict:
        """Rolling last SUSPEND_TRADES live closed approved results, oldest first.
        Suspends when the full window exists and PF or net R is under the floor."""
        e = self._entry(key(symbol, timeframe, strategy))
        window = [float(x) for x in closed_r][-SUSPEND_TRADES:]
        gains = sum(x for x in window if x > 0)
        losses = -sum(x for x in window if x < 0)
        pf = (gains / losses) if losses > 0 else (999.0 if gains > 0 else 0.0)
        e["live_n"] = len(window)
        e["live_pf"] = round(pf, 3)
        e["live_net_r"] = round(sum(window), 3)
        # only a NEW closed signal can trigger suspension, so re-passing is not undone by the same old window
        fresh = total is None or total > int(e.get("live_total") or 0)
        if total is not None:
            e["live_total"] = max(int(e.get("live_total") or 0), total)
        if fresh and len(window) >= SUSPEND_TRADES and not e["suspended"] and (pf < SUSPEND_PF or sum(window) < SUSPEND_NET_R):
            e["suspended"] = True
            e["suspended_at"] = now.isoformat()
            e["streak"] = 0
        return e

    def status(self, symbol: str, timeframe: str, strategy: str, passed: bool) -> str:
        e = self.state.get(key(symbol, timeframe, strategy), {})
        if e.get("suspended"):
            return "suspended"
        if not passed:
            return "failed"
        return "approved" if int(e.get("streak") or 0) >= PROBATION_PASSES else "probation"

    def publishable(self, symbol: str, timeframe: str, strategy: str, passed: bool) -> bool:
        return self.status(symbol, timeframe, strategy, passed) == "approved"

    def counts(self, ratings: dict) -> dict:
        out = {"approved": 0, "probation": 0, "suspended": 0}
        for (sym, tf, name), r in ratings.items():
            st = self.status(sym, tf, name, bool(r.get("ok")))
            if st in out:
                out[st] += 1
        return out


def _cap_reason(candidate: dict, open_signals: list[dict], today: int, lane: str,
                max_per_day: int, max_open_per_pair: int, max_usd_same: int) -> str | None:
    if today >= max_per_day:
        return f"daily cap reached ({max_per_day} {lane} signals per UTC day)"
    same_pair = [s for s in open_signals if s["symbol"] == candidate["symbol"]]
    if any(s["side"] != candidate["side"] for s in same_pair):
        return f"opposite {lane} signal already open on {candidate['symbol']}"
    if len(same_pair) >= max_open_per_pair:
        return f"a {lane} signal is already open on {candidate['symbol']}"
    direction = usd_direction(candidate["symbol"], candidate["side"])
    if direction:
        same_usd = [s for s in open_signals if usd_direction(s["symbol"], s["side"]) == direction]
        if len(same_usd) >= max_usd_same:
            return f"{max_usd_same} open {lane} signals already lean the same way on USD"
    return None


def cap_reason(candidate: dict, open_approved: list[dict], approved_today: int) -> str | None:
    """Why an approved candidate must not publish under the portfolio caps, or None if it may.
    open_approved includes signals already accepted earlier in the same scan."""
    return _cap_reason(candidate, open_approved, approved_today, "approved",
                       MAX_APPROVED_PER_DAY, MAX_OPEN_PER_PAIR, MAX_OPEN_USD_SAME_DIRECTION)


def watch_cap_reason(candidate: dict, open_watch: list[dict], watch_today: int) -> str | None:
    """Watch-lane caps, counted separately from approved: watch never uses approved slots.
    open_watch includes watch signals already accepted earlier in the same scan."""
    return _cap_reason(candidate, open_watch, watch_today, "watch",
                       MAX_WATCH_PER_DAY, MAX_WATCH_OPEN_PER_PAIR,
                       MAX_WATCH_OPEN_USD_SAME_DIRECTION)


def dedupe(candidates: list[dict], recent: list[dict], tf_minutes: dict) -> tuple[list[dict], list[str]]:
    """Economic dedupe: same pair and side within 3 entry bars publishes once, highest rated wins.
    Confluence is a score boost on the winner (agreement count), not its own signal.
    recent: already published signals with symbol, side, timeframe, bar_time.
    Returns (kept, reasons for dropped)."""
    def bar_ts(s: dict):
        from datetime import timezone
        t = datetime.fromisoformat(str(s["bar_time"]).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)

    reasons: list[str] = []
    # strongest first, so the first of a cluster wins and the rest fold into it as agreement
    ordered = sorted(candidates, key=lambda s: (s.get("pf") or 0) + 0.1 * (s.get("agree_count", 1) - 1), reverse=True)
    kept: list[dict] = []
    for c in ordered:
        window = timedelta(minutes=3 * tf_minutes.get(c["timeframe"], 5))
        twin = next((k for k in kept if k["symbol"] == c["symbol"] and k["side"] == c["side"]
                     and abs(bar_ts(k) - bar_ts(c)) <= window), None)
        if twin is not None:
            twin["agree_count"] = twin.get("agree_count", 1) + 1
            reasons.append(f"{c['symbol']} {c['side']} {c['strategy']} folded into {twin['strategy']} (same move)")
            continue
        already = next((r for r in recent if r["symbol"] == c["symbol"] and r["side"] == c["side"]
                        and r.get("strategy") != c["strategy"]
                        and abs(bar_ts(r) - bar_ts(c)) <= window), None)
        if already is not None:
            reasons.append(f"{c['symbol']} {c['side']} {c['strategy']} skipped, {already.get('strategy')} already published this move")
            continue
        kept.append(c)
    for k in kept:
        if k.get("agree_count", 1) > 1:
            boost = f"{k['agree_count']} strategies agree"
            k["agreement"] = f"{k['agreement']} · {boost}" if k.get("agreement") else boost
    return kept, reasons
