"""usage_light imports usage_ledger from another repo; give it a small stand-in so the tests run anywhere."""
import sys
import types
from datetime import timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def week_start(dt_utc):
    """Tuesday 02:00 UTC, as in usage_ledger.py."""
    d = dt_utc - timedelta(hours=2)
    d = d - timedelta(days=(d.weekday() - 1) % 7)
    return d.replace(hour=2, minute=0, second=0, microsecond=0)


stub = types.ModuleType("usage_ledger")
stub.AEST = timezone(timedelta(hours=10))
stub.week_start = week_start
sys.modules["usage_ledger"] = stub
