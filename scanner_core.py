"""Scanner brain, no network code: rates every (pair, timeframe, strategy) by backtest, then watches for fresh
signals and tracks how each signal ended. worker.py connects it to MT5 and Supabase."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pandas as pd

import backtest
from config import PAIRS, Rules
from strategies import NAMES, SIGNAL_FUNCS, TF_MIN, TIMEFRAMES, htf_trend
from strategy import atr as _atr, ema as _ema
from account_risk import fit_stop, stop_warning
import signal_gate
from delivery import build_delivery
from signal_gate import Gate

TOP_TF = {"M5": "H4", "M15": "D1"}   # the timeframe above the higher one, for the agreement line

log = logging.getLogger("scanner")
HIST = {"M5": 40000, "M15": 20000, "H1": 10000, "H4": 3000, "D1": 1000}   # candles used for backtests
NOT_ENOUGH_DATA = {"n": 0, "win_rate": 0.0, "pf": 0.0, "expectancy": 0.0, "max_dd": 0.0, "test_pf": 0.0, "test_n": 0, "ok": False, "grade": None,
                   "mae_med_r": None, "mae_p75_r": None, "mae_win_med_r": None, "mae_win_p75_r": None, "hold_med_bars": None, "hold_p75_bars": None}
GATE = {"M5": 5, "M15": 10, "H1": 10}   # cron mode: only look this many minutes after a candle closes (M5 = always, so a late run never misses one)
LIVE = 1500                                                              # candles used to look for a live signal


def market_open(now: datetime) -> bool:
    """Forex trades from Sunday evening to Friday evening (UTC clock). Closed all of Saturday."""
    wd, h = now.weekday(), now.hour          # Monday = 0 ... Sunday = 6
    if wd == 5:
        return False
    if wd == 6:
        return h >= 21
    if wd == 4:
        return h < 21
    return True


def fresh(rows: list[dict], hours: float = 26) -> bool:
    """True when the saved strategy results are recent enough to trust without testing again."""
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=hours)
    return bool(rows) and all(pd.Timestamp(r["updated_at"]) > cutoff for r in rows)


def _round(x: float, ref: float) -> float:
    return round(float(x), 5 if ref < 50 else 3)


class Scanner:
    def __init__(self, feed, gate: Gate | None = None):
        self.feed = feed
        self.gate = gate or Gate()
        self.ratings: dict[tuple, dict] = {}
        self.last_bar: dict[tuple, pd.Timestamp] = {}
        self.last_sent: dict[tuple, pd.Timestamp] = {}
        self.htf_cache: dict[tuple, tuple[datetime, pd.DataFrame]] = {}
        self.last_scan_stats: dict = {}

    def summary(self) -> dict:
        """What the site should tell you: how many strategy combinations exist, how many passed, and why it may be quiet."""
        combos = len(self.ratings)
        with_data = sum(1 for x in self.ratings.values() if x["n"] > 0)
        counts = self.gate.counts(self.ratings)
        approved = counts["approved"]
        if combos == 0 or with_data == 0:
            note = "No price data came back from Yahoo, so nothing could be tested. If this runs on GitHub, Yahoo may be blocking it."
        elif approved == 0:
            note = "No strategy has cleared probation yet, so no approved signals are sent. A combination must pass the daily rating test first."
        else:
            note = (f"{approved} of {combos} combinations cleared probation and may publish. "
                    f"{counts['probation']} on probation, {counts['suspended']} suspended.")
        return {"approved": approved, "combos": combos, "note": note,
                "probation": counts["probation"], "suspended": counts["suspended"]}

    def load_ratings(self, rows: list[dict]) -> None:
        for x in rows:
            self.ratings[(x["symbol"], x["timeframe"], x["strategy"])] = {
                "ok": bool(x["enabled"]), "n": x.get("trades") or 0, "win_rate": float(x.get("win_rate") or 0), "pf": float(x.get("pf") or 0),
                "expectancy": float(x.get("expectancy") or 0), "max_dd": float(x.get("max_dd") or 0), "test_pf": float(x.get("test_pf") or 0),
                "test_n": x.get("test_n") or 0, "grade": None,
                **{k: (float(x[k]) if x.get(k) is not None else None)
                   for k in ("mae_med_r", "mae_p75_r", "mae_win_med_r", "mae_win_p75_r", "hold_med_bars", "hold_p75_bars")}}

    def seed_cooldown(self, rows: list[dict]) -> None:
        for x in rows:
            key, ts = (x["symbol"], x["side"], x["timeframe"], x["strategy"]), pd.Timestamp(x["bar_time"])
            if key not in self.last_sent or ts > self.last_sent[key]:
                self.last_sent[key] = ts

    # ---- daily: which strategies deserve to send signals ---------------------
    def rate_all(self, r: Rules, now: datetime | None = None, heartbeat=None) -> list[dict]:
        now = now or datetime.utcnow()
        rows = []
        for sym in PAIRS:
            for tf, (htf, _valid, hold) in TIMEFRAMES.items():
                if heartbeat is not None:
                    try:
                        heartbeat()      # rating takes minutes; keep the lease alive so no second scanner starts
                    except Exception:
                        pass
                try:
                    df, h = self.feed.candles(sym, tf, HIST[tf]), self.feed.candles(sym, htf, HIST[htf])
                    trend = htf_trend(h, df.index, TF_MIN[htf], TF_MIN[tf], r.adx_min)
                except Exception as e:
                    log.warning("rating %s %s skipped: %s", sym, tf, e)
                    continue
                for name, fn in SIGNAL_FUNCS.items():
                    res = backtest.rate(fn(df, trend), df, hold) if len(df) > 300 else dict(NOT_ENOUGH_DATA)
                    self.gate.record_rating(sym, tf, name, bool(res["ok"]), now)
                    res = {**res, "status": self.gate.status(sym, tf, name, bool(res["ok"]))}
                    self.ratings[(sym, tf, name)] = res
                    rows.append({"symbol": sym, "timeframe": tf, "strategy": name, "enabled": res["ok"], "trades": res["n"],
                                 "win_rate": round(res["win_rate"], 4), "pf": round(res["pf"], 3), "expectancy": round(res["expectancy"], 4),
                                 "max_dd": round(res["max_dd"], 2), "test_pf": round(res["test_pf"], 3), "test_n": res["test_n"],
                                 **{k: (round(res[k], 3) if res.get(k) is not None else None)
                                    for k in ("mae_med_r", "mae_p75_r", "mae_win_med_r", "mae_win_p75_r", "hold_med_bars", "hold_p75_bars")},
                                 "updated_at": datetime.utcnow().isoformat() + "Z"})
        return rows

    # ---- every cycle: look for a signal on any candle that just closed ----------
    def _htf(self, sym: str, htf: str, now: datetime) -> pd.DataFrame:
        hit = self.htf_cache.get((sym, htf))
        if hit is None or now - hit[0] > timedelta(minutes=max(1, TF_MIN[htf] // 4)):
            hit = (now, self.feed.candles(sym, htf, min(LIVE, HIST[htf])))
            self.htf_cache[(sym, htf)] = hit
        return hit[1]

    def snapshot(self, now: datetime, r: Rules) -> list[dict]:
        """What the market looks like right now on each pair: the bigger trend, the price, the 5-minute average and the typical
        candle size. The scalp bot reads this to decide when to open small quick trades."""
        rows = []
        for sym in PAIRS:
            if sym in r.pairs_off:
                continue
            try:
                df = self.feed.candles(sym, "M5", LIVE)
                if len(df) < 300:
                    continue
                trend = int(htf_trend(self._htf(sym, "H1", now), df.index, TF_MIN["H1"], TF_MIN["M5"], r.adx_min).iloc[-1])
                px = float(df["close"].iloc[-1])
                rows.append({"symbol": sym, "trend": {1: "buy", -1: "sell", 0: "none"}[trend], "price": _round(px, px),
                             "ema50": _round(_ema(df["close"], r.ema_fast).iloc[-1], px), "atr": _round(_atr(df, r.atr_period).iloc[-1], px),
                             "candle_time": df.index[-1].isoformat(), "updated_at": now.isoformat()})
            except Exception as ex:
                log.warning("snapshot %s: %s", sym, ex)
        return rows

    def scan(self, now: datetime, r: Rules, watch: bool = True, gate_clock: bool = False,
             context: dict | None = None) -> list[dict]:
        """context (from worker): open_approved, approved_today, open_watch, watch_today,
        recent (with approved flag), news_events.
        Approved lane: combos that cleared probation, session/dedupe/cap filtered. News never blocks.
        Watch lane (default on, Emmanuel 2026-12-28): combos that have not cleared probation
        publish as approved=False, source='watch', under the same session rules (news never blocks),
        economic dedupe, cooldown and their own caps, so raw setups are visible and tracked
        to outcome without flooding. Approved takes precedence: a move that publishes
        approved never also publishes as watch, and watch never uses approved cap slots."""
        out: list[dict] = []
        stats = {"checked": 0, "triggers": 0, "published": 0, "published_approved": 0,
                 "published_watch": 0, "blocked": {}}
        self.last_scan_stats = stats
        def blocked(reason: str) -> None:
            stats["blocked"][reason] = stats["blocked"].get(reason, 0) + 1
        ctx = context or {}
        if not market_open(now) or not (r.scan_start_utc <= now.hour < r.scan_end_utc):
            return out
        if not signal_gate.in_session(now):
            return out                      # both lanes only in session hours, 07:00-21:00 UTC
        ts = pd.Timestamp(now).tz_localize("UTC") if pd.Timestamp(now).tzinfo is None else pd.Timestamp(now)
        for sym in PAIRS:
            if sym in r.pairs_off:
                continue
            for tf, (htf, valid, hold) in TIMEFRAMES.items():
                if gate_clock and (now.hour * 60 + now.minute) % TF_MIN[tf] >= GATE[tf]:
                    continue                                    # cron mode: skip while no new candle has closed
                names = [n for n in SIGNAL_FUNCS if watch or self.gate.publishable(sym, tf, n, bool(self.ratings.get((sym, tf, n), {}).get("ok")))]
                last = self.last_bar.get((sym, tf))
                if not names or (last is not None and ts < last + pd.Timedelta(minutes=2 * TF_MIN[tf])):
                    continue                                    # nothing approved, or the next candle has not closed yet
                try:
                    df = self.feed.candles(sym, tf, LIVE)
                    if len(df) < 300 or (last is not None and df.index[-1] <= last):
                        continue
                    self.last_bar[(sym, tf)] = df.index[-1]
                    bar_close = df.index[-1] + pd.Timedelta(minutes=TF_MIN[tf])
                    if ts - bar_close > pd.Timedelta(minutes=valid * TF_MIN[tf]):
                        blocked("stale_feed")
                        continue                                # stale (for example after an outage)
                    stats["checked"] += len(names)
                    trend = htf_trend(self._htf(sym, htf, now), df.index, TF_MIN[htf], TF_MIN[tf], r.adx_min)
                    spread = self.feed.spread(sym) if hasattr(self.feed, "spread") else 0.0
                    for name in names:
                        sg = SIGNAL_FUNCS[name](df, trend)
                        if sg.empty or sg.index[-1] != df.index[-1]:
                            continue
                        stats["triggers"] += 1
                        s = sg.iloc[-1]
                        if spread and spread > r.max_spread_atr * s.atr:
                            blocked("spread")
                            continue
                        side = "buy" if s.side == 1 else "sell"
                        key = (sym, side, tf, name)
                        if key in self.last_sent and df.index[-1] - self.last_sent[key] < pd.Timedelta(minutes=r.cooldown_bars * TF_MIN[tf]):
                            blocked("cooldown")
                            continue
                        approved = self.gate.publishable(sym, tf, name, bool(self.ratings.get((sym, tf, name), {}).get("ok")))
                        news_hit = signal_gate.news_nearby(sym, now, ctx.get("news_events") or [])
                        if news_hit:      # info only (Emmanuel, 2026-12-29): publish anyway
                            log.info("%s %s %s publishing through high-impact news window (%s), news does not block",
                                     sym, tf, name, news_hit)
                        self.last_sent[key] = df.index[-1]
                        rt = self.ratings.get((sym, tf, name), NOT_ENOUGH_DATA)
                        e = s.entry
                        fit = fit_stop(sym, side, e, s.sl, s.atr)
                        warn = None
                        if fit is None:
                            # too wide for the budget: publish the signal with its own stop and a clear warning, never hide it
                            fit = {"sl": s.sl, "tp1": s.tp1, "tp2": s.tp2}
                            warn = stop_warning(sym, e, s.sl)
                        agree = self._agreement(sym, tf, htf, side, df, now, r)
                        out.append({"symbol": sym, "side": side, "timeframe": tf, "htf": htf, "strategy": name, "agreement": agree, "risk_warning": warn,
                                    "entry": _round(e, e), "sl": _round(fit["sl"], e), "tp1": _round(fit["tp1"], e), "tp2": _round(fit["tp2"], e),
                                    "atr": _round(s.atr, e), "bar_time": df.index[-1].isoformat(),
                                    "expires_at": (bar_close + pd.Timedelta(minutes=valid * TF_MIN[tf])).isoformat(),
                                    "max_hold_min": hold * TF_MIN[tf], "win_rate": round(rt["win_rate"], 4),
                                    "pf": round(rt["pf"], 3), "bt_trades": rt["n"], "approved": approved,
                                    "source": "approved" if approved else "watch", "agree_count": 1,
                                    "delivery": build_delivery(side=side, entry=e, sl=fit["sl"], tp1=fit["tp1"], tp2=fit["tp2"],
                                                               rating=rt, tf_minutes=TF_MIN[tf], valid_bars=valid,
                                                               max_hold_min=hold * TF_MIN[tf], agreement=agree,
                                                               news=news_hit)})
                except Exception as ex:
                    log.warning("%s %s: %s", sym, tf, ex)
        recent = ctx.get("recent") or []
        def rank(x):   # confluence wins cap slots; delivery-aware: shallower typical pullback breaks PF ties
            pb = (x.get("delivery") or {}).get("pullback") or {}
            return (x.get("pf") or 0) + 0.1 * (x.get("agree_count", 1) - 1) - 0.05 * max(0.0, (pb.get("mae_p75_r") or 0.5) - 0.5)
        # approved first, deduped only against approved already published: an earlier watch
        # signal on the same move must never block the approved version of it
        kept, reasons = signal_gate.dedupe([c for c in out if c["approved"]],
                                           [x for x in recent if x.get("approved")], TF_MIN)
        for reason in reasons:
            blocked("dedupe")
            log.info("dedupe: %s", reason)
        open_approved = list(ctx.get("open_approved") or [])
        today = int(ctx.get("approved_today") or 0)
        final = []
        for cand in sorted(kept, key=rank, reverse=True):
            reason = signal_gate.cap_reason(cand, open_approved, today)
            if reason:
                blocked("cap")
                log.info("%s %s %s held back: %s", cand["symbol"], cand["timeframe"], cand["strategy"], reason)
                continue
            if cand.get("delivery") is not None:
                cand["delivery"]["confluence"] = cand.get("agree_count", 1)
            cand.pop("agree_count", None)
            final.append(cand)
            open_approved.append(cand)
            today += 1
        stats["published_approved"] = len(final)
        if watch:
            # watch dedupes against everything already published plus this scan's approved,
            # so the same move never appears in both lanes
            kept_w, reasons_w = signal_gate.dedupe([c for c in out if not c["approved"]],
                                                   list(recent) + final, TF_MIN)
            for reason in reasons_w:
                blocked("watch_dedupe")
                log.info("watch dedupe: %s", reason)
            open_watch = list(ctx.get("open_watch") or [])
            watch_today = int(ctx.get("watch_today") or 0)
            watch_final = []
            for cand in sorted(kept_w, key=rank, reverse=True):
                reason = signal_gate.watch_cap_reason(cand, open_watch, watch_today)
                if reason:
                    blocked("watch_cap")
                    log.info("%s %s %s watch held back: %s", cand["symbol"], cand["timeframe"], cand["strategy"], reason)
                    continue
                if cand.get("delivery") is not None:
                    cand["delivery"]["confluence"] = cand.get("agree_count", 1)
                cand.pop("agree_count", None)
                watch_final.append(cand)
                open_watch.append(cand)
                watch_today += 1
            stats["published_watch"] = len(watch_final)
            final += watch_final
        stats["published"] = len(final)
        if stats["triggers"] or stats["blocked"]:
            log.info("scan: %s", stats)      # quiet days stay diagnosable: triggers vs each block reason
        return final

    def _agreement(self, sym, tf, htf, side, df, now, r) -> str:
        """Does each higher timeframe agree with the signal? Reads 'H1 agrees · H4 agrees' or 'D1 conflicts'."""
        word = lambda v: "agrees" if v == (1 if side == "buy" else -1) else ("conflicts" if v == (-1 if side == "buy" else 1) else "neutral")
        parts = []
        try:
            t_htf = htf_trend(self._htf(sym, htf, now), df.index, TF_MIN[htf], TF_MIN[tf], r.adx_min)
            parts.append(f"{htf} {word(int(t_htf.iloc[-1]))}")
        except Exception:
            parts.append(f"{htf} unknown")
        top = TOP_TF.get(tf)
        if top:
            try:
                t_top = htf_trend(self._htf(sym, top, now), df.index, TF_MIN[top], TF_MIN[tf], r.adx_min)
                parts.append(f"{top} {word(int(t_top.iloc[-1]))}")
            except Exception:
                parts.append(f"{top} unknown")
        return " · ".join(parts)

    # ---- how did earlier signals end? ---------------------------------------------
    def outcomes(self, open_signals: list[dict], now: datetime) -> list[dict]:
        updates = []
        for s in open_signals:
            try:
                tf = s["timeframe"]
                if tf not in TIMEFRAMES:
                    continue
                hold = TIMEFRAMES[tf][2]
                df = self.feed.candles(s["symbol"], tf, 600)
                after = df[df.index > pd.Timestamp(s["bar_time"])]
                res = backtest.resolve(1 if s["side"] == "buy" else -1, s["entry"], s["sl"], s["tp1"],
                                       after["high"].values, after["low"].values, after["close"].values, hold)
                if res:
                    pip = 0.01 if s["symbol"].endswith("JPY") else 0.1 if s["symbol"] == "XAUUSD" else 0.0001
                    pips = res[1] * abs(s["entry"] - s["sl"]) / pip
                    hit_close = after.index[res[2] - 1] + pd.Timedelta(minutes=TF_MIN[tf])
                    updates.append({"id": s["id"], "outcome": res[0], "result_r": round(res[1], 3),
                                    "result_pips": round(pips, 1), "closed_at": hit_close.isoformat()})
            except Exception as ex:
                log.warning("outcome %s: %s", s.get("id"), ex)
        return updates
