"""Scanner worker. Runs all day, Monday to Friday. It only READS prices and never trades.
Prices come from Yahoo Finance (free). It can run on Railway, any Linux server, or your own PC.
With SUPABASE_URL and SUPABASE_SERVICE_KEY set, it feeds your website. Without them it runs in LOCAL mode:
signals go to Telegram and to files in the data folder."""
from __future__ import annotations
import re

import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

from cloud import load_env, rules_from
from localstore import LocalStore
from notify import format_signal, telegram
from scanner_core import Scanner, fresh, market_open
from signal_gate import Gate
from yt_rules import maybe_refresh_rules
from signal_monitor import check_signal_validity, build_alert_message
from notify_alerts import send_alert

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("worker")

TIMEOUT_REASON = "timeout"   # run_loop return value when the 5.5h limit is hit; should_chain keys off this exact string

def pd_ts(iso: str) -> float:
    """Saved rating timestamp to epoch seconds (for the once-a-day re-rate clock)."""
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()


class Db:
    """Your Supabase database (ONLINE mode)."""

    def __init__(self, url: str, key: str):
        self.url = url.rstrip("/") + "/rest/v1"
        self.h = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def _get(self, table: str, query: str) -> list:
        r = requests.get(f"{self.url}/{table}?{query}", headers=self.h, timeout=20)
        r.raise_for_status()
        return r.json()

    def _patch(self, table: str, query: str, body: dict) -> None:
        requests.patch(f"{self.url}/{table}?{query}", headers=self.h, json=body, timeout=20).raise_for_status()

    def any_receivers(self) -> bool:
        """The scanner runs while the ADMIN has signals switched on. Only the admin starts and stops it."""
        admins = requests.get(f"{self.url}/profiles?role=eq.admin&select=id", headers=self.h, timeout=20)
        admins.raise_for_status()
        ids = [a["id"] for a in admins.json()]
        if not ids:
            return False
        r = requests.get(f"{self.url}/user_settings?user_id=in.({','.join(ids)})&data->>signals_on=eq.true&select=user_id&limit=1",
                         headers=self.h, timeout=20)
        r.raise_for_status()
        return bool(r.json())

    def claim_lease(self) -> bool:
        """Only one scanner may run. The lease is the heartbeat: it is free when nobody has beaten within 3 minutes."""
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        r = requests.patch(f"{self.url}/scanner_state?id=eq.1&or=(heartbeat.is.null,heartbeat.lt.{cutoff})",
                           headers={**self.h, "Prefer": "return=representation"},
                           json={"heartbeat": now.strftime("%Y-%m-%dT%H:%M:%SZ")}, timeout=20)
        r.raise_for_status()
        return bool(r.json())

    def release_lease(self) -> None:
        self._patch("scanner_state", "id=eq.1", {"heartbeat": None})

    def set_running(self, on: bool) -> None:
        self._patch("scanner_state", "id=eq.1", {"running": on})

    def running(self) -> bool:
        return bool(self._get("scanner_state", "id=eq.1")[0]["running"])

    def beat(self, now: datetime) -> None:
        self._patch("scanner_state", "id=eq.1", {"heartbeat": now.isoformat()})

    def error(self, msg: str) -> None:
        self._patch("scanner_state", "id=eq.1", {"last_error": msg[:300]})

    def settings(self) -> dict:
        g = self._get("settings", "id=eq.1&select=data")
        return g[0]["data"] if g else {}

    def load_gate_state(self) -> dict:
        return (self.settings() or {}).get("signal_gate") or {}

    def save_gate_state(self, state: dict) -> None:
        data = {**(self.settings() or {}), "signal_gate": state}
        self._patch("settings", "id=eq.1", {"data": data})

    def news_events(self, now: datetime) -> list[dict]:
        lo = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        hi = (now + timedelta(minutes=35)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            return self._get("news_events", f"impact=eq.High&event_time=gte.{lo}&event_time=lte.{hi}&select=currency,impact,event_time,title")
        except Exception as e:
            log.warning("news calendar not readable, news info idle this cycle (signals unaffected): %s", e)
            return []

    def approved_context(self, now: datetime) -> dict:
        day = now.strftime("%Y-%m-%dT00:00:00Z")
        open_rows = self._get("signals", "approved=is.true&outcome=is.null&select=symbol,side&limit=100")
        today_rows = self._get("signals", f"approved=is.true&created_at=gte.{day}&select=id&limit=100")
        open_watch = self._get("signals", "approved=is.false&outcome=is.null&select=symbol,side&limit=100")
        watch_today = self._get("signals", f"approved=is.false&created_at=gte.{day}&select=id&limit=100")
        recent = self._get("signals", f"created_at=gte.{(now - timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ')}"
                                      "&select=symbol,side,timeframe,strategy,bar_time,approved&limit=200")
        return {"open_approved": open_rows, "approved_today": len(today_rows),
                "open_watch": open_watch, "watch_today": len(watch_today), "recent": recent,
                "news_events": self.news_events(now)}

    def live_closed(self) -> list[dict]:
        return self._get("signals", "approved=is.true&outcome=not.is.null&result_r=not.is.null"
                                    "&select=symbol,timeframe,strategy,result_r,closed_at&order=closed_at.desc&limit=1000")[::-1]  # newest 1000, back to oldest-first

    def load_stats(self) -> list[dict]:
        return self._get("strategy_stats", "select=*")

    def recent_signals(self, since_iso: str) -> list[dict]:
        return self._get("signals", f"created_at=gte.{since_iso}&select=symbol,side,timeframe,strategy,bar_time&limit=500")

    def save_yt_rules(self, rows: list[dict]) -> None:
        h = {**self.h, "Prefer": "resolution=merge-duplicates"}
        requests.post(f"{self.url}/yt_rules?on_conflict=video_id", headers=h, json=rows, timeout=20).raise_for_status()

    def save_market(self, rows: list[dict]) -> None:
        h = {**self.h, "Prefer": "resolution=merge-duplicates"}
        requests.post(f"{self.url}/market_state?on_conflict=symbol", headers=h, json=rows, timeout=20).raise_for_status()

    # delivery-profile columns (migration-11): stripped and retried if the database predates them
    OPTIONAL_STATS_COLUMNS = {"mae_med_r", "mae_p75_r", "mae_win_med_r", "mae_win_p75_r", "hold_med_bars", "hold_p75_bars"}

    def save_stats(self, rows: list[dict]) -> None:
        h = {**self.h, "Prefer": "resolution=merge-duplicates"}
        r = requests.post(f"{self.url}/strategy_stats?on_conflict=symbol,timeframe,strategy", headers=h, json=rows, timeout=30)
        if r.status_code == 400 and any(k in r.text for k in self.OPTIONAL_STATS_COLUMNS):
            log.warning("strategy_stats has no delivery columns yet: saving without them. Run migration-11.sql in Supabase.")
            rows = [{k: v for k, v in row.items() if k not in self.OPTIONAL_STATS_COLUMNS} for row in rows]
            r = requests.post(f"{self.url}/strategy_stats?on_conflict=symbol,timeframe,strategy", headers=h, json=rows, timeout=30)
        r.raise_for_status()

    def save_summary(self, summary: dict) -> None:
        known = {k: summary[k] for k in ("approved", "combos", "note") if k in summary}
        self._patch("scanner_state", "id=eq.1", {**known, "last_error": None})

    # columns added by later migrations. If one is missing from the database, the signal is still saved without it.
    OPTIONAL_SIGNAL_COLUMNS = {"agreement", "risk_warning", "ai_note", "max_hold_min", "approved", "win_rate", "pf", "bt_trades", "expires_at", "htf", "source", "delivery"}

    def new_signal(self, row: dict) -> bool:
        h = {**self.h, "Prefer": "resolution=ignore-duplicates,return=representation"}
        body = dict(row)
        for _ in range(len(self.OPTIONAL_SIGNAL_COLUMNS) + 1):
            r = requests.post(f"{self.url}/signals?on_conflict=symbol,side,timeframe,strategy,bar_time", headers=h, json=body, timeout=20)
            code = getattr(r, "status_code", 200)
            if code < 300:
                return bool(r.json())          # empty when it was a duplicate
            missing = [k for k in body if k in self.OPTIONAL_SIGNAL_COLUMNS and re.search(rf"\b{k}\b", r.text)]
            if code != 400 or not missing:
                r.raise_for_status()
            log.warning("signals table has no column %s yet: saving without it. Run the latest migration in Supabase.", ", ".join(missing))
            for k in missing:
                body.pop(k, None)
        r.raise_for_status()
        return False

    def open_signals(self, since_iso: str) -> list[dict]:
        # Every open signal is tracked to TP1/SL/expiry: page through all of them, oldest first.
        # since_iso only bounds how far back unapproved history is chased; approved rows are always included.
        rows, offset = [], 0
        while True:
            page = self._get("signals", "outcome=is.null&tp1=not.is.null"
                                        f"&or=(approved.is.true,created_at.gte.{since_iso})"
                                        f"&select=id,symbol,timeframe,side,bar_time,entry,sl,tp1&order=created_at.asc&limit=500&offset={offset}")
            rows += page
            if len(page) < 500:
                return rows
            offset += 500

    def update_signal(self, id: int, fields: dict) -> None:
        try:
            self._patch("signals", f"id=eq.{id}", fields)
        except Exception:
            if "result_pips" not in fields:
                raise
            log.warning("signals table has no result_pips column yet: saving outcome without pips")
            self._patch("signals", f"id=eq.{id}", {k: v for k, v in fields.items() if k != "result_pips"})


def make_feed():
    if (os.getenv("FEED") or "yahoo") == "mt5":
        from mt5feed import MT5Feed
        return MT5Feed(os.environ["MT5_LOGIN"], os.environ["MT5_PASSWORD"], os.environ["MT5_SERVER"], os.getenv("MT5_SUFFIX", ""))
    from yahoofeed import YahooFeed
    return YahooFeed()


def print_table(rows: list[dict]) -> None:
    print("\nStrategy test results (best first). APPROVED = passed the backtest.")
    print(f"{'pair':8}{'time':6}{'strategy':18}{'trades':>7}{'wins':>7}{'PF':>7}  status")
    for x in sorted(rows, key=lambda r: r["pf"], reverse=True)[:12]:
        print(f"{x['symbol']:8}{x['timeframe']:6}{x['strategy']:18}{x['trades']:>7}{x['win_rate'] * 100:>6.0f}%{x['pf']:>7.2f}  {'APPROVED' if x['enabled'] else 'not approved'}")
    print()


def cycle(store, sc: Scanner, now: datetime, watch: bool = True, state: dict | None = None, once: bool = False) -> int:
    """One pass: test strategies if due, look for new signals, track how old ones ended. Returns seconds to wait.
    once=True is for cron hosts: every run is a fresh start, so it reuses the saved results instead of re-testing."""
    state = state if state is not None else {}
    store.beat(now)
    if not store.running():
        return 15
    r = rules_from(store.settings())
    if not state.get("gate_loaded") and hasattr(store, "load_gate_state"):
        try:
            sc.gate = Gate(store.load_gate_state())
        except Exception as e:
            log.warning("gate state not loaded, probation starts fresh: %s", e)
        state["gate_loaded"] = True
    if not sc.ratings:
        # chain runs start fresh every 5.5h: reuse today's saved rating instead of re-testing
        # every combo for minutes while signals wait. Re-rate only when it is a day old.
        try:
            saved = store.load_stats()
        except Exception as e:
            saved = []
            log.warning("saved ratings not loaded: %s", e)
        try:
            if fresh(saved, hours=24):
                sc.load_ratings(saved)
                state["rated"] = min(pd_ts(r["updated_at"]) for r in saved)
        except Exception as e:
            sc.ratings = {}
            log.warning("saved ratings unusable, will re-test: %s", e)
    if not sc.ratings or (not once and time.time() - state.get("rated", 0.0) > 86400):      # re-test every strategy about once a day
        log.info("Testing every pair, timeframe and strategy. This takes a few minutes...")
        rows = sc.rate_all(r, now, heartbeat=lambda: store.beat(datetime.now(timezone.utc)))
        store.save_stats(rows)
        if hasattr(store, "save_gate_state"):
            store.save_gate_state(sc.gate.to_json())
        state["rated"] = time.time()
        log.info("Approved %d of %d combinations.", sum(x["enabled"] for x in rows), len(rows))
        if isinstance(store, LocalStore):
            print_table(rows)
    rows: list[dict] = []
    if hasattr(store, "save_market") and market_open(now):
        rows = sc.snapshot(now, r)
        if rows:
            store.save_market(rows)
    # monitor live signals: check validity, alert on WIN or INVALIDATED
    if hasattr(store, "load_live_signals") and rows:
        try:
            live_sigs = store.load_live_signals()
            snap_by_sym = {r["symbol"]: r for r in rows}
            for sig in live_sigs:
                snap = snap_by_sym.get(sig.get("symbol", ""))
                if not snap:
                    continue
                result = check_signal_validity(sig, snap)
                if not result:
                    continue
                if result["status"] in ("INVALIDATED", "WIN"):
                    msg = build_alert_message(sig, result, now)
                    send_alert(msg, f"[{result['status']}] {sig.get('symbol')} {sig.get('side','').upper()}")
                    # the monitor only ALERTS. Results are written by sc.outcomes(), which follows the real stop, target and hold time.
        except Exception as exc:
            log.warning("signal monitor failed: %s", exc)
    if hasattr(store, "save_summary"):
        store.save_summary(sc.summary())
    # once a day pull fresh rules from YouTube (silently skipped when keys are absent)
    today_str = now.strftime("%Y-%m-%d")
    if state.get("_yt_date") != today_str:
        maybe_refresh_rules(store)
        state["_yt_date"] = today_str
    since = (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not state.get("cooldown_seeded"):
        # a chained run must not re-publish the same move: seed cooldown from recent signals once
        try:
            sc.seed_cooldown(store.recent_signals(since))
        except Exception as e:
            log.warning("cooldown not seeded: %s", e)
        state["cooldown_seeded"] = True
    context = {}
    if hasattr(store, "approved_context"):
        try:
            context = store.approved_context(now)
        except Exception as e:
            log.warning("signal context not loaded, caps use this scan only: %s", e)
    for s in sc.scan(now, r, watch, gate_clock=once, context=context):
        if store.new_signal(s):
            msg = format_signal(s)
            log.info("New signal:\n%s", msg)
            if s.get("approved") is not False:
                telegram(msg)      # watch lane is site-only: no Telegram flood for untested setups
    if not once or now.minute % 5 == 0:
        for u in sc.outcomes(store.open_signals(since), now):
            store.update_signal(u["id"], {k: v for k, v in u.items() if k != "id"})
        # live suspension: rolling last 10 closed approved results per combination
        if hasattr(store, "live_closed"):
            try:
                by_combo: dict[tuple, list[float]] = {}
                for row in store.live_closed():
                    by_combo.setdefault((row["symbol"], row["timeframe"], row["strategy"]), []).append(float(row["result_r"]))
                changed = False
                for (sym, tf, name), rs in by_combo.items():
                    before = sc.gate.state.get(f"{sym}|{tf}|{name}", {}).get("suspended")
                    e = sc.gate.record_live(sym, tf, name, rs, now, total=len(rs))
                    if e["suspended"] and not before:
                        log.warning("%s %s %s suspended: live PF %s, net %sR over %d closed approved signals",
                                    sym, tf, name, e["live_pf"], e["live_net_r"], e["live_n"])
                        changed = True
                if changed and hasattr(store, "save_gate_state"):
                    store.save_gate_state(sc.gate.to_json())
            except Exception as e:
                log.warning("live suspension check failed: %s", e)
    return r.scan_every_sec


def run_loop(store, sc, watch: bool, max_seconds: float, state: dict,
             clock=lambda: datetime.now(timezone.utc), sleep=time.sleep, cycle_fn=None) -> str:
    """Keeps scanning until one of three things happens, then returns why it stopped:
      'stopped'  the admin pressed Stop on the site (scanner_state.running is false)
      'timeout'  the time limit for this GitHub run was reached (the site is marked paused)
      'closed'   forex is closed, so there is nothing to scan
    Nothing is left running on its own: every run has a hard limit, and the site shows paused afterwards."""
    cycle_fn = cycle_fn or cycle
    started = time.time()
    while True:
        now = clock()
        if not market_open(now):
            return "closed"
        if time.time() - started > max_seconds:
            if hasattr(store, "set_running"):
                try:
                    store.set_running(False)
                except Exception as e:
                    log.warning("could not mark scanner paused: %s", e)
            return TIMEOUT_REASON
        if hasattr(store, "running") and not store.running():
            return "stopped"
        if hasattr(store, "any_receivers") and not store.any_receivers():
            return "nobody receiving"
        try:
            wait = cycle_fn(store, sc, now, watch, state)
        except Exception as e:
            log.warning("loop error: %s", e)
            try:
                store.error(str(e))
            except Exception:
                pass
            wait = 15
        sleep(min(wait, max(0, max_seconds - (time.time() - started))))


def main() -> None:
    load_env()
    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY")
    store = Db(url, key) if url and key else LocalStore()
    local = isinstance(store, LocalStore)
    # untested watch lane: ON by default (Emmanuel, 2026-12-28). WATCH_LANE=no turns it
    # off; legacy SEND_UNAPPROVED=no also turns it off, =yes turns it on.
    watch = (os.getenv("WATCH_LANE") or os.getenv("SEND_UNAPPROVED") or "yes").lower() == "yes"
    sc = Scanner(make_feed())
    log.info("Scanner started in %s mode.", "LOCAL (files and Telegram)" if local else "ONLINE (Supabase)")
    if telegram("FX Desk scanner started."):
        log.info("Telegram is connected.")
    elif local:
        log.info("Telegram is not set up, so signals only show in this window and in the data folder.")
    state: dict = {}
    if "--once" in sys.argv:                          # cron hosts (Render Cron Job, GitHub Actions): do one pass and exit
        try:
            cycle(store, sc, datetime.now(timezone.utc), watch, state, once=True)
        except Exception as e:
            log.error("run failed: %s", e)
            try:
                store.error(str(e))
            except Exception:
                pass
            sys.exit(1)
        return
    max_minutes = float(os.getenv("MAX_RUN_MINUTES") or "330")   # GitHub allows 6 hours; stop a little before that
    if hasattr(store, "claim_lease") and not store.claim_lease():
        log.info("Another scanner is already running. This one exits without scanning, so there is never a second scan.")
        return
    try:
        reason = run_loop(store, sc, watch, max_minutes * 60, state)
    finally:
        if hasattr(store, "release_lease"):
            store.release_lease()
    log.info("Scanner stopped: %s", reason)
    try:
        if should_chain(reason, store.any_receivers() if hasattr(store, "any_receivers") else False, market_open(datetime.now(timezone.utc))):
            # run_loop marked the site paused at the time limit; the chained run would read
            # running=false and exit as "stopped", so flip it back on for the hand-over.
            if hasattr(store, "set_running"):
                store.set_running(True)
            if not chain_next_run() and hasattr(store, "set_running"):
                store.set_running(False)   # hand-over failed: do not leave the site claiming running
    except Exception as e:  # never let the hand-over fail the run: log it and finish cleanly
        log.warning("could not decide on the next run: %s", e)




def should_chain(reason: str, admin_receiving: bool, market_open_now: bool) -> bool:
    """Start the next run only when this one ended on its time limit, the admin is still on, and forex is open."""
    return reason == TIMEOUT_REASON and admin_receiving and market_open_now


def chain_next_run() -> bool:
    """Ask GitHub to start the next scanner run. Uses the built-in token, which may start this workflow again.
    Returns True only when GitHub accepted the dispatch."""
    import os
    import requests
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        log.warning("next scanner run NOT requested: GITHUB_REPOSITORY or GITHUB_TOKEN is missing")
        return False
    try:
        r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/scanner.yml/dispatches",
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                          json={"ref": "main"}, timeout=30)
        log.info("next scanner run requested: GitHub answered %s", r.status_code)
        return r.status_code in (200, 201, 204)
    except requests.RequestException as e:
        log.warning("next scanner run not requested: %s", e)
        return False

if __name__ == "__main__":
    main()
