import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.services.monitoring import PaperMonitoringSessions, PersistentPaperMonitoringSessions


class FakePersistentDatabase:
    def __init__(self):
        self.rows = {}

    def __enter__(self): return self
    def __exit__(self, *_): return False
    def commit(self): pass

    def execute(self, sql, params):
        result = type("Result", (), {"fetchone": lambda _: None, "rowcount": 1})()
        if sql.lstrip().startswith("INSERT INTO paper_view_sessions"):
            session_hash, paper_id, user_id, center_id, started, seen, expires = params
            status = "ACTIVE"
            self.rows[session_hash] = [paper_id, user_id, center_id, status, expires]
        elif "SELECT paper_id, user_id, center_id, status, expires_at" in sql:
            return type("Result", (), {"fetchone": lambda _: self.rows.get(params[0])})()
        elif "SET status='EXPIRED'" in sql:
            self.rows[params[0]][3] = "EXPIRED"
        elif "SET status='FAILED'" in sql:
            self.rows[params[0]][3] = "FAILED"
        elif "SET last_seen" in sql:
            row = self.rows.get(params[2])
            if not row or row[3] != "ACTIVE" or row[4] <= params[3]:
                result.rowcount = 0
            else:
                row[4] = params[1]
        return result


class PaperMonitoringSessionTests(unittest.TestCase):
    def test_session_is_bound_to_user_and_paper_then_expires(self):
        sessions = PaperMonitoringSessions(timeout_seconds=15)
        started = datetime.now(timezone.utc)
        session_id = sessions.start("paper", 7, 2, now=started)
        self.assertIsNotNone(sessions.active(session_id, "paper", 7, now=started + timedelta(seconds=10)))
        self.assertIsNone(sessions.active(session_id, "paper", 8, now=started + timedelta(seconds=11)))
        self.assertIsNone(sessions.active(session_id, "paper", 7, now=started + timedelta(seconds=30)))

    def test_end_revokes_session(self):
        sessions = PaperMonitoringSessions()
        session_id = sessions.start("paper", 7, 2)
        sessions.end(session_id)
        self.assertIsNone(sessions.active(session_id, "paper", 7))

    def test_persistent_session_survives_service_recreation_and_expires_closed(self):
        database = FakePersistentDatabase()
        with patch("app.services.monitoring.connect_database", return_value=database):
            started = datetime.now(timezone.utc)
            first_instance = PersistentPaperMonitoringSessions(timeout_seconds=15)
            session_id = first_instance.start("paper", 7, 2, now=started)
            restarted_instance = PersistentPaperMonitoringSessions(timeout_seconds=15)
            self.assertIsNotNone(restarted_instance.active(session_id, "paper", 7, now=started + timedelta(seconds=5)))
            self.assertIsNone(restarted_instance.active(session_id, "paper", 7, now=started + timedelta(seconds=20)))
            self.assertEqual(next(iter(database.rows.values()))[3], "EXPIRED")

    def test_persistent_heartbeat_renews_only_a_current_active_lease(self):
        database = FakePersistentDatabase()
        with patch("app.services.monitoring.connect_database", return_value=database):
            started = datetime.now(timezone.utc)
            service = PersistentPaperMonitoringSessions(timeout_seconds=15)
            session_id = service.start("paper", 7, 2, now=started)
            self.assertTrue(service.touch(session_id, now=started + timedelta(seconds=10)))
            self.assertIsNotNone(service.active(session_id, "paper", 7, now=started + timedelta(seconds=20)))
            service.end(session_id)
            self.assertFalse(service.touch(session_id, now=started + timedelta(seconds=21)))


if __name__ == "__main__":
    unittest.main()
