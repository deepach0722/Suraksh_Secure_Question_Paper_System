from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    storage_dir: str = "./storage"
    cors_origins: str = "http://localhost:5173"

    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_secure: bool = False
    minio_bucket: str = "question-papers"

    postgres_dsn: str = "postgresql://suraksh:suraksh@localhost:5432/suraksh"
    fabric_audit_url: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
