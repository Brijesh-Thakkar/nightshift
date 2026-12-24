"""Settings that every service has, read strictly from its environment."""

import os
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

COMMIT_VARIABLE = "NIGHTSHIFT_GIT_COMMIT"
LOCAL_COMMIT = "dev"
COMMIT_PATTERN = r"^(dev|[0-9a-f]{7,40})$"


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    PRODUCTION = "production"


class SettingsError(RuntimeError):
    """The settings are unusable. The message names fields and never shows values."""


class ServiceSettings(BaseSettings):
    """A service adds its own fields, and an `env_prefix` for all of them."""

    model_config = SettingsConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    environment: Environment
    database_url: SecretStr
    # Which version runs. The image build sets it, so it isn't a setting to choose.
    git_commit: str = Field(
        default=LOCAL_COMMIT, validation_alias=COMMIT_VARIABLE, pattern=COMMIT_PATTERN
    )

    @property
    def in_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @field_validator("database_url")
    @classmethod
    def check_database_url(cls, value: SecretStr) -> SecretStr:
        parse_database_url(value.get_secret_value())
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
        if self.in_production and self.git_commit == LOCAL_COMMIT:
            raise ValueError(f"production needs a real commit in {COMMIT_VARIABLE}")
        return self


def read_settings[S: ServiceSettings](kind: type[S]) -> S:
    """Read the environment, refusing unknown variables with the service's prefix.

    pydantic-settings ignores unknown environment variables even with extra="forbid",
    so a misspelled name would otherwise go unnoticed.
    """
    prefix = kind.model_config.get("env_prefix", "")
    if not prefix:
        raise SettingsError("the settings need a prefix")
    known = {
        f"{prefix}{name}".upper()
        for name, field in kind.model_fields.items()
        if field.validation_alias is None
    }
    unknown = sorted(
        name
        for name in os.environ
        if name.upper().startswith(prefix) and name.upper() not in known
    )
    if unknown:
        raise SettingsError(f"unknown settings: {', '.join(unknown)}")
    try:
        return kind()
    except ValidationError as error:
        problems = error.errors(include_input=False, include_context=False)
    # Raised outside the except block, so the original error, which holds the values,
    # isn't chained to this one.
    raise SettingsError(
        "; ".join(f"{location(item['loc'])}: {item['msg']}" for item in problems)
    )


def location(parts: tuple[int | str, ...]) -> str:
    return ".".join(str(part) for part in parts) or "settings"
