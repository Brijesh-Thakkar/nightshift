"""Settings from NIGHTSHIFT_API_* environment variables."""

import os
import re
from enum import StrEnum
from typing import Self

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from nightshift_runs.database_url import (
    DatabaseUrlError,
    has_verified_tls,
    parse_database_url,
)

PREFIX = "NIGHTSHIFT_API_"
COMMIT_VARIABLE = "NIGHTSHIFT_GIT_COMMIT"
LOCAL_COMMIT = "dev"
COMMIT_PATTERN = r"^(dev|[0-9a-f]{7,40})$"


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    PRODUCTION = "production"


class SettingsError(RuntimeError):
    """The settings are unusable. The message names fields and never shows values."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=PREFIX,
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    environment: Environment
    database_url: SecretStr
    # Shared with the edge Worker (SEC-05). The previous key is set only during a
    # rotation. docs/edge-signature.md has the steps.
    edge_hmac_key: SecretStr
    edge_hmac_previous_key: SecretStr | None = None
    # Which version runs. The image build sets it, so it isn't a setting to choose.
    git_commit: str = Field(
        default=LOCAL_COMMIT, validation_alias=COMMIT_VARIABLE, pattern=COMMIT_PATTERN
    )

    @field_validator("database_url")
    @classmethod
    def check_database_url(cls, value: SecretStr) -> SecretStr:
        parse_database_url(value.get_secret_value())
        return value

    @field_validator("edge_hmac_key", "edge_hmac_previous_key")
    @classmethod
    def check_edge_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not re.fullmatch(
            r"[0-9a-fA-F]{64}", value.get_secret_value()
        ):
            raise ValueError("must be 32 bytes, written as 64 hex characters")
        return value

    @model_validator(mode="after")
    def require_verified_tls(self) -> Self:
        if self.environment in (Environment.LOCAL, Environment.TEST):
            return self
        if not has_verified_tls(
            parse_database_url(self.database_url.get_secret_value())
        ):
            raise DatabaseUrlError(
                "database_url needs sslmode=verify-full and sslrootcert=system"
            )
        return self

    @model_validator(mode="after")
    def require_commit(self) -> Self:
        if (
            self.environment is Environment.PRODUCTION
            and self.git_commit == LOCAL_COMMIT
        ):
            raise ValueError(f"production needs a real commit in {COMMIT_VARIABLE}")
        return self

    def edge_keys(self) -> tuple[bytes, ...]:
        """Return the accepted signing keys, the current one first."""
        keys = (self.edge_hmac_key, self.edge_hmac_previous_key)
        return tuple(bytes.fromhex(key.get_secret_value()) for key in keys if key)


def load_settings() -> Settings:
    """Read the environment, refusing unknown NIGHTSHIFT_API_* variables.

    pydantic-settings ignores unknown environment variables even with extra="forbid",
    so a misspelled name would otherwise go unnoticed.
    """
    known = {
        f"{PREFIX}{name}".upper()
        for name, field in Settings.model_fields.items()
        if field.validation_alias is None
    }
    unknown = sorted(
        name
        for name in os.environ
        if name.upper().startswith(PREFIX) and name.upper() not in known
    )
    if unknown:
        raise SettingsError(f"unknown settings: {', '.join(unknown)}")
    try:
        return Settings()
    except ValidationError as error:
        problems = error.errors(include_input=False, include_context=False)
    # Raised outside the except block, so the original error, which holds the values,
    # isn't chained to this one.
    raise SettingsError(
        "; ".join(f"{location(item['loc'])}: {item['msg']}" for item in problems)
    )


def location(parts: tuple[int | str, ...]) -> str:
    return ".".join(str(part) for part in parts) or "settings"
