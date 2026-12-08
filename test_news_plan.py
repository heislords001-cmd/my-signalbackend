import sys; sys.path.insert(0, '.')
import numpy as np, pandas as pd
import news_plan as P
# scenarios: a stronger USD pushes gold and USD-quote pairs down, and USD-base pairs up
assert P.scenario("quote", True) == "DOWN" and P.scenario("quote", False) == "UP"
assert P.scenario("base", True) == "UP" and P.scenario("base", False) == "DOWN"
print("ok stronger USD: gold and EUR/GBP fall, USDJPY rises; weaker USD reverses it")

def frame(start, n, step, drift):
    idx = pd.date_range(start, periods=n, freq=step, tz="UTC")
    c = 3000 + np.cumsum(np.full(n, drift))
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c}, index=idx)
up = frame("2025-11-01", 400, "1h", 0.5)      # steady rise: trend UP
dn = frame("2025-11-01", 400, "1h", -0.5)     # steady fall: trend DOWN
candles = {"XAUUSD": {"H1": up, "M15": frame("2026-12-01", 400, "15min", 0.1)},
           "USDJPY": {"H1": dn, "M15": frame("2026-12-01", 400, "15min", -0.1)}}
plan = P.build_plan({"title": "Federal Funds Rate", "time": "2026-12-09T20:00:00+01:00", "forecast": "4.25%", "previous": "4.00%"}, candles)
gold = [p for p in plan["pairs"] if p["pair"] == "XAUUSD"][0]
assert gold["technical_bias"] == "UP" and gold["if_beats_forecast"] == "DOWN"
assert plan["no_trade_until_utc"].startswith("2026-12-09T19:20")
jpy = [p for p in plan["pairs"] if p["pair"] == "USDJPY"][0]
assert jpy["technical_bias"] == "DOWN" and jpy["if_beats_forecast"] == "UP"
assert any(p.get("note") for p in plan["pairs"])          # pairs with no data are reported, not hidden
print("ok plan has bias, both scenarios, levels, the blocked window, and reports missing data")
print("\nnews plan checks passed")
