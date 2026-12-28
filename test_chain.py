"""The scanner starts its own next run only when it hit the time limit, the admin is still on, and forex is open. No internet needed."""
import sys, logging
sys.path.insert(0, '.')
import worker
logging.disable(logging.CRITICAL)
assert worker.should_chain(worker.TIMEOUT_REASON, True, True) is True   # the exact string run_loop returns
assert worker.should_chain("time limit", True, True) is False           # the old mismatched string must not chain
print("ok time limit, admin on, forex open: the next run starts")
assert worker.should_chain(worker.TIMEOUT_REASON, False, True) is False
print("ok admin switched off: no next run")
assert worker.should_chain("market closed", True, False) is False
print("ok forex closed: no next run")
assert worker.should_chain("scanner is off", True, True) is False
print("ok stopped by hand: no next run")
print("\nchain checks passed")
