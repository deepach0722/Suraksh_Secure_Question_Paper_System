import threading

import psycopg

from ..config import settings


_schema_lock = threading.Lock()
_schema_ready = False


def ensure_center_schema():
    """Create or extend the center tables used by the master-center dashboard."""
    global _schema_ready
    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return

        with psycopg.connect(settings.postgres_dsn) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exam_centers (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    code TEXT NOT NULL UNIQUE,
                    parent_center_id INTEGER,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    registration_status TEXT NOT NULL DEFAULT 'APPROVED',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS parent_center_id INTEGER"
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )
            conn.execute(
                "ALTER TABLE exam_centers ADD COLUMN IF NOT EXISTS registration_status TEXT NOT NULL DEFAULT 'APPROVED'"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    center_id INTEGER REFERENCES exam_centers(id),
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    face_embedding JSONB
                )
                """
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS center_id INTEGER"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'CENTER_OFFICER'"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS face_embedding JSONB"
            )
            role_check = conn.execute(
                """
                SELECT pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'users'::regclass
                  AND conname = 'users_role_check'
                """
            ).fetchone()
            if role_check:
                check_definition = role_check[0]
                if "role = 'MASTER_CENTER'" not in check_definition:
                    if not check_definition.startswith("CHECK (") or not check_definition.endswith(")"):
                        raise RuntimeError("Could not safely extend the users_role_check constraint.")
                    existing_predicate = check_definition[7:-1]
                    conn.execute("ALTER TABLE users DROP CONSTRAINT users_role_check")
                    conn.execute(
                        "ALTER TABLE users ADD CONSTRAINT users_role_check "
                        f"CHECK (role = 'MASTER_CENTER' OR ({existing_predicate}))"
                    )
            else:
                conn.execute(
                    """
                    ALTER TABLE users ADD CONSTRAINT users_role_check
                    CHECK (role IN ('CONTROLLER', 'CENTER_OFFICER', 'MASTER_CENTER'))
                    """
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_assignments (
                    id BIGSERIAL PRIMARY KEY,
                    paper_id TEXT NOT NULL,
                    center_id INTEGER NOT NULL REFERENCES exam_centers(id),
                    release_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL DEFAULT 'SCHEDULED',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            conn.execute(
                "ALTER TABLE paper_assignments ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            )
            conn.execute(
                "ALTER TABLE paper_assignments ADD COLUMN IF NOT EXISTS release_at TIMESTAMPTZ"
            )
            conn.execute(
                "ALTER TABLE paper_assignments ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'SCHEDULED'"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS paper_assignments_center_idx ON paper_assignments(center_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS paper_assignments_paper_idx ON paper_assignments(paper_id)"
            )
            conn.commit()

        _schema_ready = True
