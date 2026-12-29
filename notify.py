"""Turns a signal into a message, and sends it to Telegram if Telegram is set up."""
from __future__ import annotations

import os

import requests

from strategies import NAMES


def format_signal(s: dict) -> str:
    lines = [f"{s['side'].upper()} {s['symbol']} · {s['timeframe']} · {NAMES.get(s['strategy'], s['strategy'])}"]
    if s.get("grade") == "A":
        lines.append("PREMIUM grade A: passed the stricter test.")
    if s.get("approved") is False:
        lines.append("UNTESTED WATCH: not approved, do not auto-trade. This strategy has not passed the backtest.")
    lines += [f"Entry about {s['entry']}", f"Stop {s['sl']}", f"TP1 {s['tp1']}   TP2 {s['tp2']}",
              f"Valid until {s['expires_at'][11:16]} UTC. Hold up to {s['max_hold_min'] // 60}h.", f"{s['htf']} trend agrees."]
    if s.get("pf"):
        lines.append(f"Backtest: {round(s['win_rate'] * 100)}% wins, profit factor {s['pf']}, {s['bt_trades']} trades.")
    d = s.get("delivery") or {}
    pb = d.get("pullback")
    if pb:
        lines.append(f"Expected pullback: {pb['zone'][0]}-{pb['zone'][1]} (typical {pb['mae_med_r']}R against you, "
                     f"1 in 4 trades {pb['mae_p75_r']}R; measured over {pb['sample_trades']} backtest trades).")
    if d.get("breakeven"):
        lines.append(f"Breakeven: {d['breakeven']['action']} ({d['breakeven']['price']}). Partials: half at TP1, half at TP2.")
    hold = d.get("hold") or {}
    if hold.get("median_min"):
        lines.append(f"Typical hold about {hold['median_min']}m (3 in 4 done by {hold['p75_min']}m, max {hold['max_min']}m).")
    if d.get("news_nearby"):
        lines.append(f"News nearby (info only, signal still valid): {d['news_nearby']}")
    lines.append("Prices come from a free feed. Your broker's price can differ a little, so use the distances to the stop and targets.")
    return "\n".join(lines)


def telegram(text: str) -> bool:
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return False
    try:
        return requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": chat, "text": text}, timeout=15).ok
    except requests.RequestException:
        return False
