"""Checks a finished bundle before it is accepted (LAB-13, SEC-14).

The caller hands over the search for revealing words, the known passwords, and anything
that must run without an error. Whether a baseline finds the answer is never looked at.
"""

from collections.abc import Callable, Collection, Iterator, Sequence
from pathlib import Path

import duckdb

from nightshift_core.manifest import BundleFile
from nightshift_recorder.outcome import Reason
from nightshift_telemetry.bundle import MANIFEST, Bundle, BundleError, open_bundle
from nightshift_telemetry.redaction import has_secret
from nightshift_telemetry.schema import SCHEMA, TEMPLATES, Section
from nightshift_telemetry.tables import MAP, TABLES, TEXT
from nightshift_telemetry.toolbox import TOOLS, Toolbox

type Problem = tuple[Reason, str]
type Words = Callable[[str], Sequence[str]]


def check_bundle(
    folder: Path,
    *,
    words: Words,
    passwords: Collection[str],
    hidden_changes: Collection[str],
    must_run: Collection[Callable[[Bundle], object]],
) -> list[Problem]:
    """Return what is wrong. `hidden_changes` are the IDs of the changes of the fix."""
    try:
        with open_bundle(folder) as bundle:
            found = [
                *_unknown_names(bundle),
                *_later_changes(bundle, hidden_changes),
                *_tools(bundle),
                *_runs(bundle, must_run),
            ]
    except BundleError as error:
        return [(Reason.INVALID, str(error))]
    # Many texts can have the same problem, and one line says it.
    return list(dict.fromkeys([*found, *_texts(folder, words, passwords)]))


def texts(folder: Path) -> Iterator[tuple[str, str]]:
    """Return every text in the bundle with its place: files, columns and maps."""
    for path in sorted(folder.iterdir()):
        yield "a file name", path.name
    for name in (MANIFEST, BundleFile.ALERT):
        yield name, (folder / name).read_text(encoding="utf-8")
    with duckdb.connect() as connection:
        for name, table in TABLES.items():
            source = [str(folder / name)]
            for column, kind in table.columns.items():
                if kind == TEXT:
                    chosen = [f'"{column}"']
                elif kind == MAP:
                    chosen = [
                        f'unnest(map_{x}("{column}"))' for x in ("keys", "values")
                    ]
                else:
                    continue
                for part in chosen:
                    rows = connection.execute(
                        f"SELECT DISTINCT {part} FROM read_parquet(?)",  # noqa: S608
                        source,
                    )
                    for (value,) in rows.fetchall():
                        if value is not None:
                            yield f"{name}, {column}", value


def _texts(folder: Path, words: Words, passwords: Collection[str]) -> list[Problem]:
    found: list[Problem] = []
    for place, text in texts(folder):
        if match := words(text):
            found.append((Reason.WORD, f"{place}: {', '.join(sorted(set(match)))}"))
        # The text itself is never repeated.
        if any(password in text for password in passwords):
            found.append((Reason.SECRET, f"{place} holds a password of the lab"))
        # The manifest holds hashes, which look random because they are.
        elif place != MANIFEST and has_secret(text):
            found.append((Reason.SECRET, f"{place} holds what looks like a secret"))
    return found


def _unknown_names(bundle: Bundle) -> list[Problem]:
    """Every name that the recorder itself chose must be one that the agent can read."""
    pods = SCHEMA.sections[Section.POD_FIELDS]
    labels = SCHEMA.sections[Section.METRIC_LABELS]
    logs = SCHEMA.sections[Section.LOG_FIELDS]
    reasons = set(pods["reason"].values or ())
    metrics = bundle.metric_series()
    unknown = {
        "metric": {s.metric for s in metrics} - set(SCHEMA.metrics),
        "metric label": {name for s in metrics for name, _ in s.labels} - set(labels),
        "log message": {log.template_id for log in bundle.logs()} - set(TEMPLATES),
        "log field": {name for log in bundle.logs() for name in log.fields} - set(logs),
        "pod reason": {event.reason for event in bundle.pod_events()} - reasons,
    }
    return [
        (Reason.UNKNOWN_NAME, f"{kind}: {', '.join(sorted(names))}")
        for kind, names in unknown.items()
        if names
    ]


def _later_changes(bundle: Bundle, hidden: Collection[str]) -> list[Problem]:
    there = {change.diff_ref for change in bundle.changes()}
    if there & set(hidden):
        return [(Reason.FIX_VISIBLE, "a change of the fix is in the bundle")]
    return []


def _tools(bundle: Bundle) -> list[Problem]:
    """Call every tool once with sensible arguments. Each must give an answer."""
    toolbox = Toolbox(bundle)
    start, end = bundle.window.start.isoformat(), bundle.window.end.isoformat()
    window = {"start": start, "end": end}
    service = bundle.alert.service.value
    metric = next(
        (s.metric for s in bundle.metric_series() if s.service is bundle.alert.service),
        "request_rate",
    )
    traces = [span.trace_id for span in bundle.spans()][:1] or ["none"]
    changes = [c.diff_ref for c in bundle.changes() if c.diff_ref][:1] or ["none"]
    logs = [log.template_id for log in bundle.logs()][:1] or ["none"]
    values: dict[str, object] = {
        "window": window, "service": service, "metric": metric, "trace_id": traces[0],
        "change_id": changes[0], "template_id": logs[0], "agg": "avg",
        "kind": "slow", "query": "slow database",
    }  # fmt: skip
    found: list[Problem] = []
    for name, tool in TOOLS.items():
        required = [
            key for key, item in tool.arguments.model_fields.items()
            if item.is_required()
        ]  # fmt: skip
        arguments = {key: values[key] for key in required}
        result = toolbox.call(name, arguments)
        if result.is_error:
            found.append((Reason.TOOL, f"{name}: {result.content}"))
    toolbox.triage()
    return found


def _runs(
    bundle: Bundle, must_run: Collection[Callable[[Bundle], object]]
) -> list[Problem]:
    found: list[Problem] = []
    for number, run in enumerate(must_run, 1):
        try:
            run(bundle)
        except Exception as error:  # noqa: BLE001  (any error is a reason to reject)
            kind = type(error).__name__
            found.append((Reason.BASELINE, f"baseline {number} failed: {kind}"))
    return found
