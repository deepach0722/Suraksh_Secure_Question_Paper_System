import unittest

from app.services.rate_limit import DatabaseSlidingWindowRateLimiter, SlidingWindowRateLimiter


class SlidingWindowRateLimiterTests(unittest.TestCase):
    def test_limits_attempts_until_the_sliding_window_expires(self):
        now = [10.0]
        limiter = SlidingWindowRateLimiter(limit=2, window_seconds=5, clock=lambda: now[0])
        self.assertTrue(limiter.allow("hashed-client-key"))
        now[0] += 1
        self.assertTrue(limiter.allow("hashed-client-key"))
        self.assertFalse(limiter.allow("hashed-client-key"))
        now[0] += 5
        self.assertTrue(limiter.allow("hashed-client-key"))

    def test_client_buckets_are_independent(self):
        limiter = SlidingWindowRateLimiter(limit=1, window_seconds=60)
        self.assertTrue(limiter.allow("client-a"))
        self.assertTrue(limiter.allow("client-b"))
        self.assertFalse(limiter.allow("client-a"))


class SharedRateLimitDatabase:
    def __init__(self):
        self.now = 0.0
        self.rows = {}

    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def commit(self): pass

    def execute(self, sql, params=None):
        if "DELETE FROM auth_rate_limit_buckets" in sql:
            self.rows = {key: value for key, value in self.rows.items() if value[1] > self.now}
            return type("Result", (), {"fetchone": lambda _: None})()
        key, window_seconds = params[0], params[1]
        old = self.rows.get(key)
        if old is None or old[0] <= self.now - window_seconds:
            attempts = 1
            window_start = self.now
        else:
            attempts = old[2] + 1
            window_start = old[0]
        self.rows[key] = (window_start, self.now + window_seconds, attempts)
        return type("Result", (), {"fetchone": lambda _: (attempts,)})()


class SharedRateLimiterTests(unittest.TestCase):
    def test_database_limiter_shares_buckets_across_instances_and_expires(self):
        from unittest.mock import patch

        database = SharedRateLimitDatabase()
        first_worker = DatabaseSlidingWindowRateLimiter()
        second_worker = DatabaseSlidingWindowRateLimiter()
        with patch("app.services.rate_limit.connect_database", return_value=database):
            self.assertTrue(first_worker.allow("hashed-bucket", 2, 10))
            self.assertTrue(second_worker.allow("hashed-bucket", 2, 10))
            self.assertFalse(first_worker.allow("hashed-bucket", 2, 10))
            database.now += 11
            self.assertTrue(second_worker.allow("hashed-bucket", 2, 10))


if __name__ == "__main__":
    unittest.main()
