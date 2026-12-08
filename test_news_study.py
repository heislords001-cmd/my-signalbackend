import sys; sys.path.insert(0, '.')
import pandas as pd
import news_study as N
assert N.parse_num("180K") == 180000 and N.parse_num("-6K") == -6000 and N.parse_num("4.1%") == 4.1 and N.parse_num("1.2M") == 1200000
assert N.parse_num("") is None and N.parse_num(None) is None
assert N.surprise("210K", "180K") == 1 and N.surprise("-6K", "90K") == -1 and N.surprise("90K", "90K") == 0 and N.surprise(None, "90K") is None
print("ok numbers and surprises are read correctly")
# gold: flat at 3000 until the release at 12:00, then drops to 2990 by 12:15 and 2980 by 13:00 (a stronger USD)
idx = pd.date_range("2026-12-04 11:00", periods=200, freq="15min", tz="UTC")
close = [3000.0] * 5 + [2990.0] + [2980.0] * 194
df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close}, index=idx)
t = pd.Timestamp("2026-12-04 12:00", tz="UTC")
ev = [{"title": "NFP", "event_time": t, "forecast": "90K", "actual": "210K"}]
res = N.study(ev, df)
assert res["releases"] == 1 and res["rows"][0]["hit"] is True   # stronger USD, gold fell: hypothesis held
print("ok a stronger-than-forecast release that pushed gold down counts as a hit")
res2 = N.study([{"title": "CPI", "event_time": t, "forecast": "3.0%", "actual": "2.5%"}], df)
assert res2["rows"][0]["hit"] is False                          # weaker USD, gold fell: hypothesis missed
print("ok a weaker-than-forecast release where gold fell counts as a miss")
print("\nnews study checks passed")
