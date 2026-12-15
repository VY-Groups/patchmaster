"""Runtime regressions identified during the Stage 0 mypy review."""
from datetime import datetime
import time
import asyncio

from timezone_utils import to_utc, from_utc, get_utc_offset, is_valid_timezone
from middleware.rate_limit import RateLimitEntry, is_rate_limited
from api.schedules import preview_schedule_next_runs


def test_timezone_roundtrip_and_offset():
    local = datetime(2026, 1, 15, 12, 0)
    utc = to_utc(local, "Asia/Kolkata")
    assert utc == datetime(2026, 1, 15, 6, 30)
    assert from_utc(utc, "Asia/Kolkata") == local
    assert get_utc_offset("Asia/Kolkata") == "+05:30"
    assert not is_valid_timezone("Invalid/Timezone")


def test_rate_limit_helper_uses_endpoint_tuple():
    store = {"client": RateLimitEntry(count=6, window_start=time.time())}
    assert is_rate_limited("/api/auth/login", "client", store)
    assert not is_rate_limited("/api/auth/login", "other", store)
    store["client"].window_start -= 120
    assert not is_rate_limited("/api/auth/login", "client", store)


def test_schedule_preview_uses_real_timezone():
    result = asyncio.run(preview_schedule_next_runs("0 2 * * *", "Asia/Tokyo", 2, None))
    assert len(result["upcoming_runs"]) == 2
    assert all("JST" in run["local"] and "UTC" in run["utc"]
               for run in result["upcoming_runs"])
    assert result["upcoming_runs"][1]["timestamp"] > result["upcoming_runs"][0]["timestamp"]
