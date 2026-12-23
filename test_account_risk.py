"""Stop sizing for a $10 account. No internet needed."""
import os, sys
sys.path.insert(0, '.')
os.environ.pop("ACCOUNT_USD", None); os.environ.pop("RISK_PCT", None)
import account_risk as risk

def ok(n): print("ok", n)

assert risk.budget_usd() == 0.1; ok("the default is a $10 account at 1%, so $0.10 per trade")

os.environ["RISK_PCT"] = "2"                      # the tests below use the 2% cap ($0.20) so the numbers are easy to check
assert risk.budget_usd() == 0.2

# EURUSD at 1.1000: 0.01 lots moves $1000 per 1.0 price move, so $0.20 allows a 0.0002 (2 pip) stop
f = risk.fit_stop("EURUSD", "buy", 1.1000, 1.0980, 0.0003)
assert f is not None and f["tightened"] and abs(f["sl"] - 1.0998) < 1e-9 and f["risk_usd"] <= 0.2
ok("a 20 pip stop is pulled in to 2 pips so it costs no more than $0.20")

f = risk.fit_stop("EURUSD", "sell", 1.1000, 1.1001, 0.0001)
assert f is not None and not f["tightened"] and abs(f["sl"] - 1.1001) < 1e-9
ok("a stop that already fits is left alone")

f = risk.fit_stop("EURUSD", "buy", 1.1000, 1.0980, 0.0003)
assert abs(f["tp1"] - (1.1000 + 1.5 * 0.0002)) < 1e-9 and abs(f["tp2"] - (1.1000 + 3.0 * 0.0002)) < 1e-9
ok("targets are recalculated from the new stop (1.5R and 3R)")

f = risk.fit_stop("EURUSD", "buy", 1.1000, 1.0980, 0.0012)
assert f is None
ok("a signal too volatile for the budget is skipped, not given a dangerous stop")

f = risk.fit_stop("EURUSD", "buy", 1.1000, 1.0980, 0.0010, budget=1.0)
assert f is not None and abs(f["risk_usd"] - 1.0) < 0.01
ok("the budget can be changed")

os.environ["RISK_PCT"] = "10"
assert risk.budget_usd() == 0.2; ok("RISK_PCT is capped at 2% even when set to 10%")


# a too-wide stop is published with a warning that states the cost; a fitting stop has no warning
os.environ["RISK_PCT"] = "2"
w = risk.stop_warning("EURUSD", 1.1000, 1.0980)              # 20 pips at 0.01 lots = $2.00, budget $0.20
assert w and "costs $2.00" in w and "budget $0.20" in w
assert risk.stop_warning("EURUSD", 1.1000, 1.0999) is None   # 1 pip = $0.10, fits the $0.20 budget
print("ok a too-wide stop gets a warning with its cost; a fitting stop does not")
print("warning checks passed")
