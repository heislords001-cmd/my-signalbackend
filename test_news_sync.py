import sys; sys.path.insert(0, '.')
import news_sync as N
rows = [
 {"title": "Non-Farm Payrolls", "country": "USD", "impact": "High", "date": "2026-12-04T13:30:00Z", "forecast": "180K", "previous": "150K", "actual": "210K"},
 {"title": "Bank Holiday", "country": "GBP", "impact": "Holiday", "date": "2026-12-04T10:00:00Z"},
 {"title": "Retail Sales", "country": "EUR", "impact": "Medium", "date": "2026-12-04T10:00:00Z"},
 {"title": "Broken", "country": "USD", "impact": "High"},
]
ev = N.parse(rows)
assert len(ev) == 2 and ev[0]["actual"] == "210K" and ev[0]["forecast"] == "180K"
assert ev[0]["id"] and ev[0]["id"] == N.make_id(rows[0])
print("ok parses high and medium events, keeps the actual and forecast, drops holidays and broken rows")
print("news sync checks passed")
