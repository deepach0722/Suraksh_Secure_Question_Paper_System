from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    storage_dir: str = "./storage"
    cors_origins: str = "http://localhost:5173"

    supabase_url: str
    supabase_key: str
    supabase_bucket: str = "encrypted-papers"

    postgres_dsn: str
    fabric_audit_url: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )


settings = Settings()
