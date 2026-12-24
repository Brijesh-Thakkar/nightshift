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
    HttpSource,
    read_pins,
)

type Origin = Annotated[str, Field(pattern=r"^https://[a-z0-9.-]+$")]


class Settings(ServiceSettings):
    model_config = SettingsConfigDict(env_prefix="NIGHTSHIFT_WORKER_")

    # Who may call: a token for this audience, from this service account.
    task_audience: Annotated[str, Field(min_length=1, max_length=200)]
    task_account: Annotated[str, Field(pattern=r"^[a-z0-9-]+@[a-z0-9.-]+$")]
    bundle_origin: Origin | None = None
    # Only outside production.
    bundle_folder: Path | None = None
    pins_file: Path | None = None

    @model_validator(mode="after")
    def know_one_source(self) -> Self:
        if (self.bundle_origin is None) == (self.bundle_folder is None):
            raise ValueError("set bundle_origin or bundle_folder, and not both")
        if self.in_production and (self.bundle_folder or self.pins_file):
            raise ValueError("production uses the bundle host and the built-in pins")
        return self

    def bundles(self) -> BundleSource:
        if self.bundle_folder is not None:
            return FolderSource(self.bundle_folder)
        if self.bundle_origin is None:
            raise ValueError("no source of bundles")
        return HttpSource(self.bundle_origin)

    def pins(self) -> dict[str, str]:
        return read_pins(self.pins_file or PINS)


def load_settings() -> Settings:
    return read_settings(Settings)
