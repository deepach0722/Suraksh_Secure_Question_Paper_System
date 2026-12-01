"""In-process fail-closed monitoring leases for released-paper viewing."""
import secrets
import hashlib
from datetime import datetime, timezone

from .database import connect_database


class PaperMonitoringSessions:
    def __init__(self, timeout_seconds=15):
        self.timeout_seconds = timeout_seconds
        self.sessions = {}

    def start(self, paper_id, user_id, center_id, now=None):
        now = now or datetime.now(timezone.utc)
        self.prune(now)
        session_id = secrets.token_urlsafe(32)
        self.sessions[session_id] = {
            "paper_id": paper_id, "user_id": str(user_id), "center_id": center_id,
            "last_seen": now, "active": True,
        }
        return session_id

    def active(self, session_id, paper_id, user_id, now=None):
        session = self.sessions.get(session_id or "")
        if not session or not session["active"]:
            return None
        now = now or datetime.now(timezone.utc)
        if ((now - session["last_seen"]).total_seconds() > self.timeout_seconds or
                session["paper_id"] != paper_id or session["user_id"] != str(user_id)):
            session["active"] = False
            return None
        return session

    def end(self, session_id):
        session = self.sessions.get(session_id or "")
        if session:
            session["active"] = False

    def touch(self, session_id, now=None):
        session = self.sessions.get(session_id or "")
        if session:
            session["last_seen"] = now or datetime.now(timezone.utc)

    def prune(self, now=None):
        now = now or datetime.now(timezone.utc)
        expired = [key for key, session in self.sessions.items()
                   if (now - session["last_seen"]).total_seconds() > self.timeout_seconds * 4]
        for key in expired:
            self.sessions.pop(key, None)


class PersistentPaperMonitoringSessions:
    """Database-backed lease; only a hash of the bearer session id is stored."""
    def __init__(self, timeout_seconds=15):
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _hash(session_id):
        return hashlib.sha256((session_id or "").encode()).hexdigest()

    def start(self, paper_id, user_id, center_id, now=None):
        from datetime import timedelta
        now = now or datetime.now(timezone.utc)
        session_id = secrets.token_urlsafe(32)
        with connect_database() as conn:
            conn.execute("""INSERT INTO paper_view_sessions
                (session_hash, paper_id, user_id, center_id, status, started_at, last_seen, expires_at)
                VALUES (%s, %s, %s, %s, 'ACTIVE', %s, %s, %s)""",
                (self._hash(session_id), paper_id, int(user_id), int(center_id), now, now,
                 now + timedelta(seconds=self.timeout_seconds)))
            conn.commit()
        return session_id

    def active(self, session_id, paper_id, user_id, now=None):
        now = now or datetime.now(timezone.utc)
        with connect_database() as conn:
            row = conn.execute("""SELECT paper_id, user_id, center_id, status, expires_at
                FROM paper_view_sessions WHERE session_hash = %s""", (self._hash(session_id),)).fetchone()
            if not row:
                return None
            if row[3] != "ACTIVE" or row[4] <= now or row[0] != paper_id or str(row[1]) != str(user_id):
                if row[3] == "ACTIVE" and row[4] <= now:
                    conn.execute("UPDATE paper_view_sessions SET status='EXPIRED' WHERE session_hash=%s AND status='ACTIVE'", (self._hash(session_id),))
                    conn.commit()
                return None
        return {"paper_id": row[0], "user_id": str(row[1]), "center_id": row[2], "active": True}

    def touch(self, session_id, now=None):
        from datetime import timedelta
        now = now or datetime.now(timezone.utc)
        with connect_database() as conn:
            result = conn.execute("""UPDATE paper_view_sessions SET last_seen=%s, expires_at=%s
                WHERE session_hash=%s AND status='ACTIVE' AND expires_at>%s""",
                (now, now + timedelta(seconds=self.timeout_seconds), self._hash(session_id), now))
            conn.commit()
            return result.rowcount == 1

    def end(self, session_id, paper_id=None, user_id=None):
        with connect_database() as conn:
            sql = "UPDATE paper_view_sessions SET status='FAILED' WHERE session_hash=%s AND status='ACTIVE'"
            params = [self._hash(session_id)]
            if paper_id is not None:
                sql += " AND paper_id=%s"
                params.append(paper_id)
            if user_id is not None:
                sql += " AND user_id=%s"
                params.append(int(user_id))
            result = conn.execute(sql, tuple(params))
            conn.commit()
            return result.rowcount == 1
