"""Database connection boundary and development-target safety checks."""

from ..config import settings, validate_development_database_url


def validate_database_target(database_url: str, app_env: str) -> str:
    """Reject non-local targets whenever code is running in development."""
    if app_env == "development":
        return validate_development_database_url(database_url)
    if app_env != "production":
        raise ValueError("APP_ENV must be development or production.")
    return database_url


def connect_database(database_url: str | None = None, **kwargs):
    """Connect only after validating the selected target for the active env."""
    target = database_url or settings.database_dsn
    target = validate_database_target(target, settings.app_env)
    return _connect_driver(target, **kwargs)


def _connect_driver(database_url: str, **kwargs):
    # Keep config/target validation usable without importing the PostgreSQL
    # driver. The driver is loaded only for an actual connection attempt.
    import psycopg

    return psycopg.connect(database_url, **kwargs)
