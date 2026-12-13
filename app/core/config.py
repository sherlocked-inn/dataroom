from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "DataRoom API"
    debug: bool = False

    database_url: str = "postgresql+asyncpg://dataroom:dataroom@localhost:5432/dataroom"

    jwt_secret_key: str = "dev-secret-change-in-production-at-least-32-chars"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    storage_backend: Literal["s3", "local"] = "local"
    local_storage_dir: str = "./local_storage"

    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket_name: str = "dataroom-files"
    s3_region: str = "us-east-1"

    max_upload_size_mb: int = 25

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
