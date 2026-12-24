"""Settings from NIGHTSHIFT_WORKER_* environment variables.

The model and its key have names of their own, which packages/agent reads.
"""

from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

from nightshift_runs.service_settings import ServiceSettings, read_settings
from nightshift_worker.bundles import (
    PINS,
    BundleSource,
    FolderSource,
    Pins,
    ReleaseSource,
    read_pins,
)


class Settings(ServiceSettings):
    model_config = SettingsConfigDict(env_prefix="NIGHTSHIFT_WORKER_")

    # Who may call: a token for this audience, from this service account.
    task_audience: Annotated[str, Field(min_length=1, max_length=200)]
    task_account: Annotated[str, Field(pattern=r"^[a-z0-9-]+@[a-z0-9.-]+$")]
    # Only outside production, which uses our releases and the pins in the image.
    bundle_folder: Path | None = None
    pins_file: Path | None = None
    # What the provider allows the whole project in a minute. Google shows the real
    # numbers only in AI Studio, so these stay below what is reported.
    llm_requests_per_minute: Annotated[int, Field(ge=1, le=10_000)] = 10
    # A single prompt can have 90,000 tokens, and has to fit.
    llm_tokens_per_minute: Annotated[int, Field(ge=90_000, le=100_000_000)] = 200_000

    @model_validator(mode="after")
    def use_our_releases_in_production(self) -> Self:
        if self.in_production and (self.bundle_folder or self.pins_file):
            raise ValueError("production uses our releases and the built-in pins")
        return self

    def bundles(self) -> BundleSource:
        if self.bundle_folder is not None:
            return FolderSource(self.bundle_folder)
        # Without a release there are no pins either, so nothing is ever fetched.
        return ReleaseSource(self.pins().release or "bundles-0")

    def pins(self) -> Pins:
        return read_pins(self.pins_file or PINS)


def load_settings() -> Settings:
    return read_settings(Settings)
