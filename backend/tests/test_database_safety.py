import unittest
from unittest.mock import patch

from app.config import Settings, validate_development_database_url
from app.services.database import connect_database, validate_database_target


LOCAL_DEVELOPMENT_URL = (
    "postgresql://suraksh_dev:local-placeholder@127.0.0.1:54329/suraksh_dev"
)


class DevelopmentDatabaseSafetyTests(unittest.TestCase):
    def test_development_settings_accept_only_a_local_dev_database(self):
        settings = Settings(
            _env_file=None,
            app_env="development",
            database_url=LOCAL_DEVELOPMENT_URL,
            jwt_secret="synthetic-development-secret",
        )
        self.assertEqual(settings.database_dsn, LOCAL_DEVELOPMENT_URL)

    def test_local_database_url_is_accepted(self):
        self.assertEqual(
            validate_development_database_url(LOCAL_DEVELOPMENT_URL),
            LOCAL_DEVELOPMENT_URL,
        )

    def test_development_migration_rejects_a_hosted_production_target(self):
        hosted_target = (
            "postgresql://synthetic-user:synthetic-password@"
            "db.production.example:5432/postgres"
        )
        with self.assertRaisesRegex(ValueError, "loopback host"):
            validate_database_target(hosted_target, "development")

    def test_development_rejects_local_non_dev_database_names(self):
        with self.assertRaisesRegex(ValueError, "end in _dev"):
            validate_database_target(
                "postgresql://127.0.0.1:54329/postgres", "development"
            )

    def test_development_rejects_connection_query_host_overrides(self):
        with self.assertRaisesRegex(ValueError, "cannot override"):
            validate_database_target(
                f"{LOCAL_DEVELOPMENT_URL}?host=remote.example", "development"
            )

    def test_runtime_connection_rejects_hosted_target_before_connecting(self):
        hosted_target = "postgresql://user:password@db.production.example/postgres"
        with patch("app.services.database.settings.app_env", "development"):
            with patch("app.services.database._connect_driver") as connect:
                with self.assertRaisesRegex(ValueError, "loopback host"):
                    connect_database(hosted_target)
                connect.assert_not_called()

    def test_production_target_selection_remains_unchanged(self):
        hosted_target = "postgresql://user:password@db.production.example/postgres"
        self.assertEqual(
            validate_database_target(hosted_target, "production"), hosted_target
        )


if __name__ == "__main__":
    unittest.main()
