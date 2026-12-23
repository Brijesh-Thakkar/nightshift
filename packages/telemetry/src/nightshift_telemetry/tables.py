"""The Parquet tables of a bundle: names, columns and types (PRD section 5.5).

The recorder writes exactly these columns. The PRD leaves some details open, and
they are fixed here:

- Every time is stored with a time zone, in UTC.
- `duration` is in milliseconds.
- `diff_ref` is the change's ID, such as `chg_a1`. Labels name decoys by that ID.
- `k8s.parquet` counts pod states and events.
- `recovery.parquet` has the columns of `metrics.parquet`.
"""

from dataclasses import dataclass

from nightshift_core.manifest import BundleFile

TIME = "TIMESTAMP WITH TIME ZONE"
TEXT = "VARCHAR"
NUMBER = "DOUBLE"
COUNT = "BIGINT"
MAP = "MAP(VARCHAR, VARCHAR)"


@dataclass(frozen=True)
class Table:
    """`service` is None if the table has no column with a component ID."""

    name: str
    columns: dict[str, str]
    time: str = "ts"
    service: str | None = "service"
    optional: frozenset[str] = frozenset()

    @property
    def required(self) -> list[str]:
        return [name for name in self.columns if name not in self.optional]


_METRICS = {
    "ts": TIME,
    "service": TEXT,
    "metric": TEXT,
    "labels": MAP,
    "value": NUMBER,
}

TABLES = {
    BundleFile.METRICS: Table("metrics", _METRICS, optional=frozenset({"value"})),
    BundleFile.LOGS: Table(
        "logs",
        {
            "ts": TIME,
            "service": TEXT,
            "severity": TEXT,
            "template_id": TEXT,
            "fields": MAP,
            "trace_id": TEXT,
        },
        optional=frozenset({"trace_id"}),
    ),
    BundleFile.TRACES: Table(
        "traces",
        {
            "trace_id": TEXT,
            "span_id": TEXT,
            "parent_id": TEXT,
            "service": TEXT,
            "operation": TEXT,
            "start": TIME,
            "duration": NUMBER,
            "status": TEXT,
        },
        time="start",
        optional=frozenset({"parent_id"}),
    ),
    BundleFile.CHANGES: Table(
        "changes",
        {
            "ts": TIME,
            "kind": TEXT,
            "target": TEXT,
            "actor_role": TEXT,
            "summary": TEXT,
            "diff_ref": TEXT,
        },
        service=None,
        optional=frozenset({"diff_ref"}),
    ),
    BundleFile.K8S: Table(
        "k8s",
        {
            "ts": TIME,
            "service": TEXT,
            "pod": TEXT,
            "kind": TEXT,
            "reason": TEXT,
            "count": COUNT,
        },
    ),
    BundleFile.RECOVERY: Table("recovery", _METRICS, optional=frozenset({"value"})),
}
