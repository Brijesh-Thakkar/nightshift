"""Write small, valid incident bundles from code. No incident has been recorded yet.

The numbers are made up to test the code. They are never results.
"""

import hashlib
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb

START = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
FAULT_SECOND = 300
ALERT_SECOND = 420
END_SECOND = 720
STEP = 15

COLUMNS = {
    "metrics": "ts TIMESTAMPTZ, service VARCHAR, metric VARCHAR, "
    "labels MAP(VARCHAR, VARCHAR), value DOUBLE",
    "logs": "ts TIMESTAMPTZ, service VARCHAR, severity VARCHAR, template_id VARCHAR, "
    "fields MAP(VARCHAR, VARCHAR), trace_id VARCHAR",
    "traces": "trace_id VARCHAR, span_id VARCHAR, parent_id VARCHAR, service VARCHAR, "
    'operation VARCHAR, "start" TIMESTAMPTZ, duration DOUBLE, status VARCHAR',
    "changes": "ts TIMESTAMPTZ, kind VARCHAR, target VARCHAR, actor_role VARCHAR, "
    "summary VARCHAR, diff_ref VARCHAR",
    "k8s": "ts TIMESTAMPTZ, service VARCHAR, pod VARCHAR, kind VARCHAR, "
    "reason VARCHAR, count BIGINT",
    "recovery": "ts TIMESTAMPTZ, service VARCHAR, metric VARCHAR, "
    "labels MAP(VARCHAR, VARCHAR), value DOUBLE",
}

type Row = tuple[object, ...]
type Shape = Callable[[int], float | None]


def at(second: float) -> datetime:
    return START + timedelta(seconds=second)


def steady(level: float, wobble: float = 1.0) -> Shape:
    """A normal series: it moves between level - wobble and level + wobble."""
    return lambda second: level + wobble * ((second // STEP) % 3 - 1)


def step(before: Shape, after: Shape, second: int = FAULT_SECOND) -> Shape:
    return lambda now: before(now) if now < second else after(now)


def series(service: str, metric: str, shape: Shape) -> list[Row]:
    return [
        (at(second), service, metric, {}, shape(second))
        for second in range(0, END_SECOND + 1, STEP)
    ]


def write_parquet(path: Path, columns: str, rows: Iterable[Row]) -> None:
    """Write one table. `columns` is a DuckDB column list from this file.

    The rows go through a JSON file, because inserting them one by one is slow.
    """
    with duckdb.connect() as connection:
        connection.execute("SET threads = 1")
        connection.execute(f"CREATE TABLE data ({columns})")
        described = connection.execute("DESCRIBE data").fetchall()
        types = {name: kind for name, kind, *_ in described}
        lines = [
            json.dumps(dict(zip(types, row, strict=True)), default=datetime.isoformat)
            for row in rows
        ]
        if lines:
            source = path.with_suffix(".ndjson")
            source.write_text("\n".join(lines), encoding="utf-8")
            connection.execute(
                "INSERT INTO data SELECT * FROM read_json("  # noqa: S608
                f"'{source}', format = 'newline_delimited', columns = {types})"
            )
            source.unlink()
        connection.execute(f"COPY data TO '{path}' (FORMAT parquet)")


@dataclass
class BundleBuilder:
    """Change any field, then call `write`."""

    incident_id: str = "inc_0001"
    alert_service: str = "gateway"
    services: Sequence[str] = ("gateway", "checkout", "inventory")
    metrics: list[Row] = field(default_factory=list)
    logs: list[Row] = field(default_factory=list)
    traces: list[Row] = field(default_factory=list)
    changes: list[Row] = field(default_factory=list)
    k8s: list[Row] = field(default_factory=list)
    recovery: list[Row] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=lambda: dict(COLUMNS))

    def write(self, parent: Path) -> Path:
        folder = parent / self.incident_id
        folder.mkdir(parents=True)
        for name, columns in self.columns.items():
            write_parquet(folder / f"{name}.parquet", columns, getattr(self, name))
        alert = {
            "schema_version": "1.0",
            "incident_id": self.incident_id,
            "objective": "checkout_success",
            "service": self.alert_service,
            "fired_at": at(ALERT_SECOND).isoformat(),
            "observed": 91.5,
            "target": 99.0,
            "summary": "Checkout success is below its objective.",
        }
        (folder / "alert.json").write_text(json.dumps(alert), encoding="utf-8")
        self.write_manifest(folder)
        return folder

    def write_manifest(self, folder: Path) -> None:
        """Write the manifest again, for example after a test changed a file."""
        names = ["alert.json", *(f"{name}.parquet" for name in COLUMNS)]
        manifest: dict[str, Any] = {
            "schema_version": "1.0",
            "incident_id": self.incident_id,
            "window": {"start": at(0).isoformat(), "end": at(END_SECOND).isoformat()},
            "services": list(self.services),
            "files": {
                name: {
                    "sha256": hashlib.sha256((folder / name).read_bytes()).hexdigest(),
                    "size_bytes": (folder / name).stat().st_size,
                }
                for name in names
            },
        }
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def example(incident_id: str = "inc_0001") -> BundleBuilder:
    """`inventory` gets slow and logs errors, and the services that call it follow."""
    metrics = [
        *series("inventory", "latency_p95_ms", step(steady(20), steady(400))),
        *series("inventory", "error_rate", step(steady(1, 0.5), steady(30))),
        *series("checkout", "latency_p95_ms", step(steady(60, 3), steady(450))),
        *series("checkout", "cpu_percent", steady(30)),
        *series("gateway", "latency_p95_ms", step(steady(100, 10), steady(300, 10))),
        *series("gateway", "cpu_percent", steady(20)),
    ]
    logs: list[Row] = [
        (at(second), "inventory", "ERROR", "db_timeout", {}, None)
        for second in range(FAULT_SECOND, END_SECOND, 5)
    ]
    logs += [
        (at(second), "gateway", "INFO", "request_done", {"route": "/cart"}, "t1")
        for second in range(0, END_SECOND, 5)
    ]
    traces: list[Row] = [
        (
            f"t{second}",
            f"s{second}{service}",
            None,
            service,
            "handle",
            at(second),
            slow if second >= FAULT_SECOND and service == "inventory" else 20.0,
            "ok",
        )
        for second in range(0, END_SECOND, 5)
        for service, slow in (("inventory", 400.0), ("gateway", 100.0))
    ]
    return BundleBuilder(
        incident_id=incident_id,
        metrics=metrics,
        logs=logs,
        traces=traces,
        changes=[(at(290), "deploy", "catalog", "ci", "Release 7", "chg_a1")],
        k8s=[(at(10), "gateway", "gateway-1", "state", "Running", 1)],
        recovery=[(at(END_SECOND + 60), "gateway", "error_rate", {}, 0.0)],
    )
