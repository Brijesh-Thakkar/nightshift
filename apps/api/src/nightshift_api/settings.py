"""Settings from NIGHTSHIFT_API_* environment variables."""

import os
import re
from enum import StrEnum
from typing import Self

from pydantic import SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from nightshift_api.database_url import (
    DatabaseUrlError,
    has_verified_tls,
    parse_database_url,
)

PREFIX = "NIGHTSHIFT_API_"


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    PRODUCTION = "production"


class SettingsError(RuntimeError):
    """The settings are unusable. The message names fields and never shows values."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=PREFIX, extra="forbid", frozen=True, hide_input_in_errors=True
    )

    environment: Environment
    database_url: SecretStr
    # Shared with the edge Worker (SEC-05). The previous key is set only during a
    # rotation. docs/edge-signature.md has the steps.
    edge_hmac_key: SecretStr
    edge_hmac_previous_key: SecretStr | None = None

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

    def edge_keys(self) -> tuple[bytes, ...]:
        """Return the accepted signing keys, the current one first."""
        keys = (self.edge_hmac_key, self.edge_hmac_previous_key)
        return tuple(bytes.fromhex(key.get_secret_value()) for key in keys if key)


def load_settings() -> Settings:
    """Read the environment, refusing unknown NIGHTSHIFT_API_* variables.

    pydantic-settings ignores unknown environment variables even with extra="forbid",
    so a misspelled name would otherwise go unnoticed.
    """
    known = {f"{PREFIX}{name}".upper() for name in Settings.model_fields}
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
