"""The base for every schema that crosses a boundary (SEC-11)."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

type SchemaVersion = Literal["1.0"]


class StrictModel(BaseModel):
    """Refuses unknown fields, type conversions, NaN and changes after validation.

    Parse files with `model_validate_json`: strict mode then reads times and enums
    from their JSON text, and refuses numbers in their place.
    """

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        allow_inf_nan=False,
        validate_by_name=True,
        validate_by_alias=True,
    )


def _require_utc(value: datetime) -> datetime:
    if value.utcoffset() != timedelta(0):
        raise ValueError("the time must be in UTC")
    return value.astimezone(UTC)


type UtcTime = Annotated[AwareDatetime, AfterValidator(_require_utc)]
type Text = Annotated[str, Field(min_length=1, max_length=400)]
type IncidentId = Annotated[str, Field(pattern=r"^inc_[a-z0-9]{4,32}$")]
type EvidenceId = Annotated[str, Field(pattern=r"^ev_[0-9]{3,6}$")]
type ChangeId = Annotated[str, Field(pattern=r"^chg_[a-z0-9]{1,32}$")]
type Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
