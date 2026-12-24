"""Turns objectives.yaml into the Prometheus rules (LAB-06): `make lab-rules`.

The alerts use several windows and burn rates, as in chapter 5 of Google's SRE workbook:
https://sre.google/workbook/alerting-on-slos/
"""

import json
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

FOLDER = Path(__file__).resolve().parent
SOURCE = FOLDER / "objectives.yaml"
OUTPUT = FOLDER / "manifests" / "telemetry" / "config" / "rules.yaml"

REQUESTS = "http_server_requests_total"
DURATION = "http_server_request_duration_seconds"
ORDERS = 'orders_total{service_name="checkout",result="placed"}'
DELIVERY = "messaging_delivery_duration_seconds_bucket"
# The window for the current value, which the recorder and `make lab-status` show.
CURRENT_WINDOW = "1m"

type Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,40}$")]
type AlertName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Za-z]{2,40}$")]
type Window = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,2}[sm]$")]
type Route = Annotated[str, StringConstraints(pattern=r"^/[a-z/_{}]*$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Objective(Strict):
    id: Name
    alert: AlertName
    summary: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    service: Name
    kind: Literal["success", "latency", "delivery"]
    target: Annotated[float, Field(gt=0)]
    percentile: Annotated[float, Field(gt=0, lt=100)] | None = None
    within_s: Annotated[int, Field(gt=0)] | None = None
    method: Literal["GET", "POST", "PUT", "DELETE"] | None = None
    route: Route | None = None

    @model_validator(mode="after")
    def check_kind(self) -> Self:
        if self.kind != "latency" and self.target >= 100:
            raise ValueError("a success target is a percentage below 100")
        if (self.kind == "latency") != (self.percentile is not None):
            raise ValueError("a latency objective, and no other, has a percentile")
        if (self.kind == "delivery") != (self.within_s is not None):
            raise ValueError("a delivery objective, and no other, has a time limit")
        return self

    @property
    def budget(self) -> float:
        """The share of requests that may be bad."""
        good = self.target if self.percentile is None else self.percentile
        return round((100 - good) / 100, 6)

    def requests(self, metric: str, window: str, *extra: str) -> str:
        labels = [f'service_name="{self.service}"']
        if self.method:
            labels.append(f'http_request_method="{self.method}"')
        if self.route:
            labels.append(f'http_route="{self.route}"')
        return f"rate({metric}{{{','.join([*labels, *extra])}}}[{window}])"

    def bad_ratio(self, window: str) -> str:
        if self.kind == "success":
            bad = self.requests(REQUESTS, window, 'http_response_status_code=~"5.."')
            total = self.requests(REQUESTS, window)
            # Without any failure there is no such series, and nothing to divide.
            return f"(sum({bad}) or vector(0)) / sum({total})"
        if self.kind == "delivery":
            # Counting late ones is not enough: while the notifier is stuck, there are
            # none. The number is only nearly right for a moment when it catches up.
            on_time = (
                f'{DELIVERY}{{service_name="{self.service}",'
                f'le=~"{self.within_s}(\\\\.0)?"}}'
            )
            share = (
                f"(sum(rate({on_time}[{window}])) or vector(0))"
                f" / sum(rate({ORDERS}[{window}]))"
            )
            return f"clamp_min(1 - {share}, 0)"
        fast = self.requests(f"{DURATION}_bucket", window, f'le="{self.target / 1000}"')
        total = self.requests(f"{DURATION}_count", window)
        return f"1 - sum({fast}) / sum({total})"

    def current(self) -> str:
        """In percent for success, and in ms for latency, as in alert.json."""
        if self.percentile is None:
            return f"100 * (1 - {self.bad_ratio(CURRENT_WINDOW)})"
        buckets = self.requests(f"{DURATION}_bucket", CURRENT_WINDOW)
        share = self.percentile / 100
        return f"1000 * histogram_quantile({share}, sum by (le) ({buckets}))"


class BurnRate(Strict):
    severity: Literal["page", "ticket"]
    factor: Annotated[float, Field(gt=1)]
    long: Window
    short: Window


class Settings(Strict):
    objectives: Annotated[tuple[Objective, ...], Field(min_length=1)]
    burn_rates: Annotated[tuple[BurnRate, ...], Field(min_length=1)]
    evaluation_interval: Window

    def windows(self) -> list[str]:
        return list(
            dict.fromkeys(
                window for rate in self.burn_rates for window in (rate.short, rate.long)
            )
        )


def load(path: Path = SOURCE) -> Settings:
    return Settings.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def recorded(kind: str, window: str, objective: Objective) -> str:
    return f'objective:{kind}:rate{window}{{objective="{objective.id}"}}'


def rules(settings: Settings) -> dict[str, object]:
    found: list[dict[str, object]] = []
    for item in settings.objectives:
        labels = {"objective": item.id, "service": item.service}
        found.extend(
            {
                "record": f"objective:bad_ratio:rate{window}",
                "expr": item.bad_ratio(window),
                "labels": labels,
            }
            for window in settings.windows()
        )
        found.append(
            {
                "record": f"objective:current:rate{CURRENT_WINDOW}",
                "expr": item.current(),
                "labels": labels,
            }
        )
        for rate in settings.burn_rates:
            limit = round(rate.factor * item.budget, 6)
            found.append(
                {
                    "alert": item.alert,
                    "expr": " and ".join(
                        f"{recorded('bad_ratio', window, item)} > {limit}"
                        for window in (rate.long, rate.short)
                    ),
                    "labels": {**labels, "severity": rate.severity},
                    "annotations": {
                        "summary": item.summary,
                        "target": f"{item.target:g}",
                    },
                }
            )
    group = {
        "name": "objectives",
        "interval": settings.evaluation_interval,
        "rules": found,
    }
    return {"groups": [group]}


def render(settings: Settings) -> str:
    # JSON is also YAML. Going through it drops the anchors that yaml.dump would write.
    plain = json.loads(json.dumps(rules(settings)))
    return (
        "# Generated from lab/deploy/objectives.yaml by `make lab-rules`. "
        "Don't edit it.\n" + yaml.safe_dump(plain, sort_keys=False, width=1000)
    )


if __name__ == "__main__":
    OUTPUT.write_text(render(load()), encoding="utf-8")
