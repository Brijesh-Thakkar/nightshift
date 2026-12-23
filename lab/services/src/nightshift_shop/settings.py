"""Settings from SHOP_* environment variables, shared by every service."""

import hashlib
import json
from pathlib import Path

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VERSION_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,63}$"


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SHOP_",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    version: str = Field(default="0.1.0", pattern=VERSION_PATTERN)
    flags_file: Path | None = None
    flags_interval_s: float = Field(default=1.0, gt=0, le=60)
    # No telemetry is sent when this is not set.
    otlp_endpoint: HttpUrl | None = Field(
        default=None, validation_alias="OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    metric_interval_s: float = Field(default=10.0, gt=0, le=300)
    max_body_bytes: int = Field(default=16_384, ge=1, le=1_048_576)
    upstream_timeout_s: float = Field(default=1.0, gt=0, le=30)
    # Attempts in total, so 1 means that nothing is retried.
    upstream_attempts: int = Field(default=3, ge=1, le=5)


class DatabaseSettings(ServiceSettings):
    database_url: SecretStr
    pool_size: int = Field(default=4, ge=1, le=50)
    pool_timeout_s: float = Field(default=1.0, gt=0, le=30)
    statement_timeout_ms: int = Field(default=2_000, ge=1, le=60_000)

    @field_validator("database_url")
    @classmethod
    def check_scheme(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql://"):
            raise ValueError("must start with postgresql://")
        return value


class RedisSettings(ServiceSettings):
    redis_url: SecretStr
    redis_timeout_s: float = Field(default=1.0, gt=0, le=30)

    @field_validator("redis_url")
    @classmethod
    def check_redis_scheme(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("must start with redis:// or rediss://")
        return value


def config_digest(settings: ServiceSettings) -> str:
    """Identify a configuration in the logs. Secrets are masked before hashing."""
    values = json.dumps(settings.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(values.encode()).hexdigest()[:12]
