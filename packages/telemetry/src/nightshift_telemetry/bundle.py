"""Read one recorded incident, after checking all of it (PRD section 5.5).

A bundle is untrusted input. Nothing is used before the file list, sizes, SHA-256
hashes, schema version, column types and component names have been checked.

DuckDB may open files in the bundle's own folder only, and its configuration is
locked. It could still write there, so this module offers no way to run SQL.

The text in a bundle can be written by an attacker. The sanitizer from PRD section
6.5 has to sit between this module and any tool. Error messages here never repeat
text from a bundle.
"""

import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path

import duckdb
from pydantic import ValidationError

from nightshift_core.alert import Alert
from nightshift_core.components import ComponentId
from nightshift_core.manifest import BundleFile, Manifest, Window
from nightshift_core.model import StrictModel
from nightshift_telemetry.backend import Change, LogLine, MetricSeries, PodEvent, Span
from nightshift_telemetry.tables import TABLES, Table

MANIFEST = "manifest.json"
MAX_JSON_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 15 * 1024 * 1024
MAX_ROWS = 2_000_000  # For each table. A small Parquet file can hold very many rows.


class BundleError(Exception):
    """The bundle is not valid, so none of it may be used."""


@dataclass(frozen=True)
class Bundle:
    """A checked bundle, and the replay version of TelemetryBackend.

    Its recovery data is left out on purpose.
    """

    manifest: Manifest
    alert: Alert
    _connection: duckdb.DuckDBPyConnection

    @property
    def window(self) -> Window:
        return self.manifest.window

    @property
    def services(self) -> tuple[ComponentId, ...]:
        return self.manifest.services

    def metric_series(self) -> list[MetricSeries]:
        rows = self._connection.execute(
            "SELECT service, metric, labels, list(epoch_us(ts) ORDER BY ts, value), "
            "list(value ORDER BY ts, value) FROM metrics GROUP BY ALL ORDER BY ALL"
        ).fetchall()
        return [
            MetricSeries(
                service=ComponentId(service),
                metric=metric,
                labels=tuple(sorted(labels.items())),
                times=[time / 1e6 for time in times],
                values=values,
            )
            for service, metric, labels, times, values in rows
        ]

    def logs(self) -> list[LogLine]:
        rows = self._connection.execute(
            "SELECT epoch_us(ts), service, severity, template_id, fields, trace_id "
            "FROM logs ORDER BY ALL"
        ).fetchall()
        return [
            LogLine(time / 1e6, ComponentId(service), severity, template, fields, trace)
            for time, service, severity, template, fields, trace in rows
        ]

    def spans(self) -> list[Span]:
        rows = self._connection.execute(
            'SELECT epoch_us("start"), service, duration, status, trace_id, span_id, '
            "parent_id, operation FROM traces ORDER BY ALL"
        ).fetchall()
        return [
            Span(start / 1e6, ComponentId(service), duration, status, *names)
            for start, service, duration, status, *names in rows
        ]

    def changes(self) -> list[Change]:
        rows = self._connection.execute(
            "SELECT epoch_us(ts), kind, target, actor_role, summary, diff_ref "
            "FROM changes ORDER BY ALL"
        ).fetchall()
        return [Change(time / 1e6, *values) for time, *values in rows]

    def pod_events(self) -> list[PodEvent]:
        rows = self._connection.execute(
            "SELECT epoch_us(ts), service, pod, kind, reason, count "
            "FROM k8s ORDER BY ALL"
        ).fetchall()
        return [
            PodEvent(time / 1e6, ComponentId(service), *values)
            for time, service, *values in rows
        ]


@contextmanager
def open_bundle(folder: Path) -> Iterator[Bundle]:
    """Check a bundle and open it. Raises BundleError if anything is wrong."""
    folder = _checked_folder(folder)
    sizes = _checked_files(folder)
    manifest = _parse(Manifest, folder / MANIFEST, sizes[MANIFEST])
    if folder.name != manifest.incident_id:
        raise BundleError("the folder's name isn't the incident ID in the manifest")
    for name, entry in manifest.files.items():
        if sizes[name] != entry.size_bytes:
            raise BundleError(f"{name.value} doesn't have the size in the manifest")
        if _sha256(folder / name) != entry.sha256:
            raise BundleError(f"{name.value} doesn't match its SHA-256")
    alert = _parse(Alert, folder / BundleFile.ALERT, sizes[BundleFile.ALERT])
    if alert.incident_id != manifest.incident_id:
        raise BundleError("alert.json belongs to another incident")
    if not manifest.window.start <= alert.fired_at <= manifest.window.end:
        raise BundleError("alert.json has a time outside the window")
    with _locked_connection(folder) as connection:
        for name, table in TABLES.items():
            _load(connection, folder / name, table, manifest)
        connection.execute("DROP TABLE recovery")
        yield Bundle(manifest, alert, connection)


def _checked_folder(folder: Path) -> Path:
    if folder.is_symlink() or not folder.is_dir():
        raise BundleError("the bundle must be a folder, and not a link to one")
    folder = folder.resolve()
    if any(character in str(folder) for character in "*?[]{}'\\"):
        raise BundleError("the path has a character that DuckDB treats as a pattern")
    return folder


def _checked_files(folder: Path) -> dict[str, int]:
    """Return the size of each file, after checking the list, types and sizes."""
    with os.scandir(folder) as entries:
        found = {entry.name: entry.stat(follow_symlinks=False) for entry in entries}
    if set(found) != {MANIFEST, *BundleFile}:
        raise BundleError("the files aren't exactly the ones that a bundle has")
    for name, status in found.items():
        if not stat.S_ISREG(status.st_mode):
            raise BundleError(f"{name} is not a regular file")
        if name.endswith(".json") and status.st_size > MAX_JSON_BYTES:
            raise BundleError(f"{name} is too large")
    sizes = {name: status.st_size for name, status in found.items()}
    if sum(sizes.values()) > MAX_BUNDLE_BYTES:
        raise BundleError("the bundle is too large")
    return sizes


def _parse[M: StrictModel](model: type[M], path: Path, size: int) -> M:
    with _open(path) as file:
        content = file.read(size)
    try:
        return model.model_validate_json(content)
    except ValidationError as error:
        problems = error.error_count()
        message = f"{path.name} doesn't match its schema ({problems} problems)"
        raise BundleError(message) from None


def _open(path: Path) -> BufferedReader:
    """Open a file, and fail if it was replaced by a link since the check."""
    return open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")


def _sha256(path: Path) -> str:
    with _open(path) as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


@contextmanager
def _locked_connection(folder: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """The order matters: the allowed folder can't change once access is off."""
    connection = duckdb.connect(
        ":memory:",
        config={
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
            "allow_community_extensions": "false",
            "memory_limit": "1GB",
            "temp_directory": "",
            "threads": "2",
        },
    )
    try:
        connection.execute(f"SET allowed_directories = ['{folder}/']")
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        yield connection
    finally:
        connection.close()


def _load(
    connection: duckdb.DuckDBPyConnection, path: Path, table: Table, manifest: Manifest
) -> None:
    """Check one Parquet file and copy it into memory."""
    source = "read_parquet(?, hive_partitioning = false)"
    file = [str(path)]
    try:
        described = connection.execute(f"DESCRIBE SELECT * FROM {source}", file)  # noqa: S608
        if {row[0]: row[1] for row in described.fetchall()} != table.columns:
            raise BundleError(f"{path.name} has the wrong columns or types")
        counted = connection.execute(f"SELECT count(*) FROM {source}", file)  # noqa: S608
        if _number(counted) > MAX_ROWS:
            raise BundleError(f"{path.name} has too many rows")
        connection.execute(f"CREATE TABLE {table.name} AS SELECT * FROM {source}", file)  # noqa: S608
        _check_rows(connection, path.name, table, manifest)
    except duckdb.Error as error:
        kind = type(error).__name__
        raise BundleError(f"{path.name} can't be read ({kind})") from None


def _check_rows(
    connection: duckdb.DuckDBPyConnection, name: str, table: Table, manifest: Manifest
) -> None:
    # Every name in these statements comes from tables.py.
    missing = " OR ".join(f'"{column}" IS NULL' for column in table.required)
    rows = f"SELECT count(*) FROM {table.name} WHERE"  # noqa: S608
    if _number(connection.execute(f"{rows} {missing}")):
        raise BundleError(f"{name} has a missing value in a required column")
    if table.service is not None:
        known = [[component.value for component in ComponentId]]
        condition = f"NOT list_contains(?, {table.service})"
        if _number(connection.execute(f"{rows} {condition}", known)):
            raise BundleError(f"{name} names an unknown service")
    if table.name != "recovery":
        end = int(manifest.window.end.timestamp() * 1e6)
        condition = f'epoch_us("{table.time}") > ?'
        if _number(connection.execute(f"{rows} {condition}", [end])):
            raise BundleError(f"{name} has data from after the window")


def _number(result: duckdb.DuckDBPyConnection) -> int:
    row = result.fetchone()
    return int(row[0]) if row else 0
