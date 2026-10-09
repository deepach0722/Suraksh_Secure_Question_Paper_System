-- Master-center / sub-center support.
-- Existing exam_centers, users, and paper_assignments data is preserved.

CREATE TABLE IF NOT EXISTS exam_centers (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    code TEXT NOT NULL UNIQUE,
    parent_center_id INTEGER,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    registration_status TEXT NOT NULL DEFAULT 'APPROVED',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE exam_centers
    ADD COLUMN IF NOT EXISTS parent_center_id INTEGER;
ALTER TABLE exam_centers
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE exam_centers
    ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE exam_centers
    ADD COLUMN IF NOT EXISTS registration_status TEXT NOT NULL DEFAULT 'APPROVED';

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    center_id INTEGER REFERENCES exam_centers(id),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    face_embedding JSONB
);

ALTER TABLE users ADD COLUMN IF NOT EXISTS center_id INTEGER;
ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'CENTER_OFFICER';
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS face_embedding JSONB;

-- Keep the existing role check intact while allowing Master Center accounts.
DO $$
DECLARE
    existing_role_check TEXT;
    existing_role_predicate TEXT;
BEGIN
    SELECT pg_get_constraintdef(oid)
    INTO existing_role_check
    FROM pg_constraint
    WHERE conrelid = 'users'::regclass
      AND conname = 'users_role_check';

    IF existing_role_check IS NULL THEN
        ALTER TABLE users ADD CONSTRAINT users_role_check
            CHECK (role IN ('CONTROLLER', 'CENTER_OFFICER', 'MASTER_CENTER'));
    ELSIF existing_role_check LIKE '%role = ''MASTER_CENTER''%' THEN
        NULL;
    ELSE
        IF existing_role_check NOT LIKE 'CHECK (%' OR right(existing_role_check, 1) <> ')' THEN
            RAISE EXCEPTION 'Could not safely extend users_role_check';
        END IF;
        existing_role_predicate := substr(existing_role_check, 8, length(existing_role_check) - 8);
        ALTER TABLE users DROP CONSTRAINT users_role_check;
        EXECUTE format(
            'ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role = %L OR (%s))',
            'MASTER_CENTER',
            existing_role_predicate
        );
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS paper_assignments (
    id BIGSERIAL PRIMARY KEY,
    paper_id TEXT NOT NULL,
    center_id INTEGER NOT NULL REFERENCES exam_centers(id),
    release_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'SCHEDULED',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE paper_assignments
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE paper_assignments
    ADD COLUMN IF NOT EXISTS release_at TIMESTAMPTZ;
ALTER TABLE paper_assignments
    ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'SCHEDULED';

CREATE INDEX IF NOT EXISTS paper_assignments_center_idx
    ON paper_assignments(center_id);
CREATE INDEX IF NOT EXISTS paper_assignments_paper_idx
    ON paper_assignments(paper_id);
