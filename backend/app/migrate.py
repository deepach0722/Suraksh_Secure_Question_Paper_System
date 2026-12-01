"""Explicit, development-only runner for the checked-in SQL migrations.

Nothing applies migrations at application startup. Run this module with
``APP_ENV=development`` and ``--apply`` only when intentionally migrating the
local development database.
"""

import argparse
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import BASE_DIR, settings
from .services.database import connect_database, validate_database_target


MIGRATION_FILES = (
    "001_center_hierarchy.sql",
    "002_question_banks_and_bloom.sql",
    "003_topics_blueprints_generated_papers.sql",
    "004_adaptive_risk.sql",
    "005_question_bank_source_encryption.sql",
    "006_question_bank_content_encryption.sql",
)


def validated_development_target() -> tuple[str, str]:
    if settings.app_env != "development":
        raise RuntimeError("This migration command only runs in development.")
    target = validate_database_target(settings.database_dsn, settings.app_env)
    parsed = urlsplit(target)
    return parsed.hostname or "", unquote(parsed.path.lstrip("/"))


def apply_migrations() -> None:
    # Validate before every migration and verify the connected database identity
    # inside that migration's transaction. The connection wrapper rechecks the
    # local-only URL immediately before opening each socket.
    migration_dir = BASE_DIR / "migrations"

    for filename in MIGRATION_FILES:
        _, expected_database = validated_development_target()
        sql = (migration_dir / filename).read_text(encoding="utf-8")
        with connect_database() as conn:
            actual_database = conn.execute("SELECT current_database()").fetchone()[0]
            if actual_database != expected_database:
                raise RuntimeError(
                    f"Refusing {filename}: connected database identity did not match the verified development target."
                )
            conn.execute(sql)
        print(f"Applied {filename}")


def apply_migration_003() -> None:
    """Apply migration 003 only when its prerequisite relations already exist."""
    _, expected_database = validated_development_target()
    prerequisites = ("exam_centers", "question_banks", "question_bank_questions", "users")
    with connect_database() as conn:
        actual_database = conn.execute("SELECT current_database()").fetchone()[0]
        if actual_database != expected_database:
            raise RuntimeError("Refusing migration 003: connected database identity did not match the verified development target.")
        rows = conn.execute(
            "SELECT name, to_regclass('public.' || name) IS NOT NULL FROM unnest(%s::text[]) AS required(name)",
            (list(prerequisites),),
        ).fetchall()
        missing = [name for name, exists in rows if not exists]
        if missing:
            raise RuntimeError("Migration 003 was not applied; prerequisite tables are missing: " + ", ".join(missing))
        sql = (BASE_DIR / "migrations" / "003_topics_blueprints_generated_papers.sql").read_text(encoding="utf-8")
        conn.execute(sql)
    print("Applied 003_topics_blueprints_generated_papers.sql")


def apply_migration_004() -> None:
    """Apply risk persistence only after confirming migration 003's risk table."""
    _, expected_database = validated_development_target()
    with connect_database() as conn:
        actual_database = conn.execute("SELECT current_database()").fetchone()[0]
        if actual_database != expected_database:
            raise RuntimeError("Refusing migration 004: connected database identity did not match the verified development target.")
        exists = conn.execute("SELECT to_regclass('public.login_risk_events')").fetchone()[0]
        if exists is None:
            raise RuntimeError("Migration 004 requires login_risk_events from migration 003.")
        sql = (BASE_DIR / "migrations" / "004_adaptive_risk.sql").read_text(encoding="utf-8")
        conn.execute(sql)
    print("Applied 004_adaptive_risk.sql")


def apply_migration_005() -> None:
    """Apply only additive source-encryption metadata after verifying banks exist."""
    _, expected_database = validated_development_target()
    with connect_database() as conn:
        actual_database = conn.execute("SELECT current_database()").fetchone()[0]
        if actual_database != expected_database:
            raise RuntimeError("Refusing migration 005: connected database identity did not match the verified development target.")
        exists = conn.execute("SELECT to_regclass('public.question_banks')").fetchone()[0]
        if exists is None:
            raise RuntimeError("Migration 005 requires question_banks.")
        sql = (BASE_DIR / "migrations" / "005_question_bank_source_encryption.sql").read_text(encoding="utf-8")
        conn.execute(sql)
    print("Applied 005_question_bank_source_encryption.sql")


def apply_migration_006() -> None:
    """Add encrypted content columns without rewriting existing question data."""
    _, expected_database = validated_development_target()
    with connect_database() as conn:
        actual_database = conn.execute("SELECT current_database()").fetchone()[0]
        if actual_database != expected_database:
            raise RuntimeError("Refusing migration 006: connected database identity did not match the verified development target.")
        exists = conn.execute("SELECT to_regclass('public.question_bank_questions')").fetchone()[0]
        if exists is None:
            raise RuntimeError("Migration 006 requires question_bank_questions.")
        sql = (BASE_DIR / "migrations" / "006_question_bank_content_encryption.sql").read_text(encoding="utf-8")
        conn.execute(sql)
    print("Applied 006_question_bank_content_encryption.sql")


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Suraksh migrations to local development PostgreSQL.")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="execute additive migrations against the validated local development database",
    )
    parser.add_argument(
        "--check-connection",
        action="store_true",
        help="connect and report the local database identity without changing schema",
    )
    parser.add_argument("--apply-003", action="store_true", help="apply only migration 003 after checking its prerequisites")
    parser.add_argument("--apply-004", action="store_true", help="apply only migration 004 after checking its prerequisites")
    parser.add_argument("--apply-005", action="store_true", help="apply only additive source-encryption metadata")
    parser.add_argument("--apply-006", action="store_true", help="add encrypted question-content columns only")
    args = parser.parse_args()
    if sum((args.apply, args.apply_003, args.apply_004, args.apply_005, args.apply_006, args.check_connection)) > 1:
        parser.error("Choose only one action.")

    try:
        host, database_name = validated_development_target()
    except (RuntimeError, ValueError) as exc:
        parser.error(str(exc))

    if not args.apply and not args.apply_003 and not args.apply_004 and not args.apply_005 and not args.apply_006:
        if args.check_connection:
            with connect_database() as conn:
                row = conn.execute("SELECT current_database()").fetchone()
            print(
                "Local PostgreSQL connection verified: "
                f"host={host}, database={row[0]}, environment={settings.app_env}."
            )
            return 0
        print(f"Development target validated: host={host}, database={database_name}. No migration applied.")
        print("Pass --apply to execute the additive migrations.")
        return 0

    try:
        if args.apply_003:
            apply_migration_003()
        elif args.apply_004:
            apply_migration_004()
        elif args.apply_005:
            apply_migration_005()
        elif args.apply_006:
            apply_migration_006()
        else:
            apply_migrations()
    except RuntimeError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
