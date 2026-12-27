"""fintrack.auth LoginThrottle."""

from unittest.mock import patch

from fintrack.auth.throttle import LoginThrottle


def test_locks_after_max_failures_and_expires():
    t = LoginThrottle(max_failures=3, window_seconds=60)
    with patch("fintrack.auth.throttle.time.monotonic", return_value=1000.0):
        t.fail("ip:1", "user:a")
        t.fail("ip:1", "user:a")
        assert t.retry_after("ip:1") == 0
        t.fail("ip:1", "user:a")
        assert 0 < t.retry_after("ip:1") <= 61
        # Either key being locked is enough.
        assert t.retry_after("ip:2", "user:a") > 0
        assert t.retry_after("ip:2", "user:b") == 0
    with patch("fintrack.auth.throttle.time.monotonic", return_value=1061.0):
        assert t.retry_after("ip:1", "user:a") == 0


def test_reset_clears_failures():
    t = LoginThrottle(max_failures=1, window_seconds=60)
    t.fail("k")
    assert t.retry_after("k") > 0
    t.reset("k")
    assert t.retry_after("k") == 0
