"""Small process-local sliding-window limiter for authentication endpoints.

This reduces opportunistic abuse on a single application worker. Deployments
with multiple workers should put an equivalent limit at the shared gateway.
"""
from collections import deque
from threading import Lock
from time import monotonic

from .database import connect_database


class SlidingWindowRateLimiter:
    def __init__(self, limit: int, window_seconds: int, clock=monotonic):
        self.limit = limit
        self.window_seconds = window_seconds
        self.clock = clock
        self._lock = Lock()
        self._attempts = {}

    def allow(self, key: str) -> bool:
        now = self.clock()
        cutoff = now - self.window_seconds
        with self._lock:
            attempts = self._attempts.setdefault(key, deque())
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            allowed = len(attempts) < self.limit
            if allowed:
                attempts.append(now)
            # Prune empty keys and cap stale-key accumulation.
            if not attempts:
                self._attempts.pop(key, None)
            if len(self._attempts) > 10000:
                for stale_key, bucket in list(self._attempts.items()):
                    while bucket and bucket[0] <= cutoff:
                        bucket.popleft()
                    if not bucket:
                        self._attempts.pop(stale_key, None)
            return allowed


class DatabaseSlidingWindowRateLimiter:
    """Atomic shared rate buckets for multiple backend workers."""

    def allow(self, key_hash: str, limit: int, window_seconds: int) -> bool:
        with connect_database() as conn:
            conn.execute("DELETE FROM auth_rate_limit_buckets WHERE expires_at <= NOW()")
            row = conn.execute(
                """INSERT INTO auth_rate_limit_buckets
                       (bucket_hash, window_started_at, attempts, expires_at)
                   VALUES (%s, NOW(), 1, NOW() + make_interval(secs => %s))
                   ON CONFLICT (bucket_hash) DO UPDATE SET
                     attempts=CASE
                       WHEN auth_rate_limit_buckets.window_started_at <= NOW() - make_interval(secs => %s)
                         THEN 1 ELSE auth_rate_limit_buckets.attempts + 1 END,
                     window_started_at=CASE
                       WHEN auth_rate_limit_buckets.window_started_at <= NOW() - make_interval(secs => %s)
                         THEN NOW() ELSE auth_rate_limit_buckets.window_started_at END,
                     expires_at=NOW() + make_interval(secs => %s)
                   RETURNING attempts""",
                (key_hash, window_seconds, window_seconds, window_seconds, window_seconds),
            ).fetchone()
            conn.commit()
        return bool(row and int(row[0]) <= limit)
