"""Settings from NIGHTSHIFT_API_* environment variables."""

import re
from typing import Annotated, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import SettingsConfigDict

from nightshift_runs.service_settings import (
    COMMIT_PATTERN,
    Environment,
    ServiceSettings,
    SettingsError,
    read_settings,
)

__all__ = [
    "COMMIT_PATTERN",
    "Environment",
    "Settings",
    "SettingsError",
    "load_settings",
]


class Settings(ServiceSettings):
    model_config = SettingsConfigDict(env_prefix="NIGHTSHIFT_API_")

    # Shared with the edge Worker (SEC-05). The previous key is set only during a
    # rotation. docs/edge-signature.md has the steps.
    edge_hmac_key: SecretStr
    edge_hmac_previous_key: SecretStr | None = None
    # Where runs go. Without all three, nobody can start one, and the rest works.
    task_queue: (
        Annotated[
            str,
            Field(
                pattern=r"^projects/[a-z0-9-]+/locations/[a-z0-9-]+/queues/[a-z0-9-]+$"
            ),
        ]
        | None
    ) = None
    worker_url: Annotated[str, Field(pattern=r"^https://[a-z0-9.-]+$")] | None = None
    task_account: Annotated[str, Field(pattern=r"^[a-z0-9-]+@[a-z0-9.-]+$")] | None = (
        None
    )

    @field_validator("edge_hmac_key", "edge_hmac_previous_key")
    @classmethod
    def check_edge_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not re.fullmatch(
            r"[0-9a-fA-F]{64}", value.get_secret_value()
        ):
            raise ValueError("must be 32 bytes, written as 64 hex characters")
        return value

    # What the LLM provider allows the whole project in a day, which begins at midnight
    # in California. Google shows the real number only in AI Studio, so this stays below
    # what is reported. A paid model can have a higher one.
    llm_requests_per_day: Annotated[int, Field(ge=0, le=1_000_000)] = 450
    # On a free tier, Google may use what it gets. Visitors have to be told.
    llm_free_tier: bool = True

    @model_validator(mode="after")
    def know_the_whole_queue(self) -> Self:
        parts = (self.task_queue, self.worker_url, self.task_account)
        if any(parts) and not all(parts):
            raise ValueError("task_queue, worker_url and task_account belong together")
        return self

    def edge_keys(self) -> tuple[bytes, ...]:
        """Return the accepted signing keys, the current one first."""
        keys = (self.edge_hmac_key, self.edge_hmac_previous_key)
        return tuple(bytes.fromhex(key.get_secret_value()) for key in keys if key)


def load_settings() -> Settings:
    return read_settings(Settings)
