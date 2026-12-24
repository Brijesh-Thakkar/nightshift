"""Writes the files of one bundle (PRD section 5.5).

The label isn't known here, and there is no way to hand one over. It belongs in a folder
of its own.
"""

import hashlib
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from nightshift_core.alert import Alert
from nightshift_core.components import SERVICES
from nightshift_core.manifest import BundleFile, FileEntry, Manifest, Window
from nightshift_recorder.export import RecordError, Row, Tables
from nightshift_telemetry.bundle import MANIFEST, MAX_BUNDLE_BYTES
from nightshift_telemetry.tables import TABLES, Table


def new_incident_id() -> str:
    """A random ID, so it can't say anything about the incident or its order."""
    return f"inc_{secrets.token_hex(6)}"


@dataclass(frozen=True)
class Span:
    """The recorded time, in seconds since 1970."""

    start: float
    end: float

    @property
    def window(self) -> Window:
        begin, stop = (datetime.fromtimestamp(t, UTC) for t in (self.start, self.end))
        return Window(start=begin, end=stop)


def write_bundle(parent: Path, alert: Alert, span: Span, tables: Tables) -> Path:
    folder = parent / alert.incident_id
    folder.mkdir(parents=True)
    (folder / BundleFile.ALERT).write_text(alert.model_dump_json(), encoding="utf-8")
    for name, table in TABLES.items():
        write_table(folder / name, table, getattr(tables, table.name))
    files = {
        name: FileEntry(
            sha256=hashlib.sha256((folder / name).read_bytes()).hexdigest(),
            size_bytes=(folder / name).stat().st_size,
        )
        for name in BundleFile
    }
    manifest = Manifest(
        schema_version="1.0",
        incident_id=alert.incident_id,
        window=span.window,
        services=SERVICES,
        files=files,
    )
    (folder / MANIFEST).write_text(manifest.model_dump_json(), encoding="utf-8")
    size = sum(path.stat().st_size for path in folder.iterdir())
    if size > MAX_BUNDLE_BYTES:
        raise RecordError(f"the bundle has {size / 1e6:.1f} MB, which is too much")
    return folder


def write_table(path: Path, table: Table, rows: Sequence[Row]) -> None:
    """Write one Parquet file. The rows go through a JSON file, because that is fast."""
    columns = ", ".join(f'"{name}" {kind}' for name, kind in table.columns.items())
    source = path.with_suffix(".ndjson")
    if "'" in str(path):
        raise RecordError("the folder's name has a quotation mark")
    with duckdb.connect() as connection:
        connection.execute("SET threads = 2")
        connection.execute(f"CREATE TABLE data ({columns})")
        if rows:
            with source.open("w", encoding="utf-8") as file:
                file.writelines(json.dumps(row) + "\n" for row in rows)
            connection.execute(
                "INSERT INTO data BY NAME SELECT * FROM read_json("  # noqa: S608
                f"'{source}', format = 'newline_delimited', columns = {table.columns})"
            )
            source.unlink()
        connection.execute(
            f"COPY (SELECT * FROM data ORDER BY \"{table.time}\") TO '{path}'"  # noqa: S608
            " (FORMAT parquet, COMPRESSION zstd)"
        )
