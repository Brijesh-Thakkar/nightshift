"""Save a finished run as files that the site plays without a backend (UI-02).

    make export-run SITE=https://... RUN_ID=run_...

It reads the public API like any visitor, so it needs no password and can't save
anything that visitors may not see. Every file says that it is recorded (PRD 4.3).
"""

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx2
from local_postgres import ROOT
from pydantic import Field, ValidationError

from nightshift_api.views import Incident, Incidents, Run, RunEvents
from nightshift_core.model import StrictModel, UtcTime
from nightshift_runs.events import NumberedEvent, RunId
from nightshift_runs.states import RunState

PUBLIC = ROOT / "apps" / "web" / "public" / "recorded"
INDEX = "index.json"
MAX_PAGES = 100
TIMEOUT_S = 15


class ExportError(Exception):
    """This run can't be saved."""


class RecordedRun(StrictModel):
    """`mode` is how the page knows that it must never call this run live."""

    schema_version: Literal["1.0"] = "1.0"
    mode: Literal["recorded"] = "recorded"
    recorded_at: UtcTime
    incident: Incident
    run: Run
    events: Annotated[tuple[NumberedEvent, ...], Field(min_length=1, max_length=2000)]


class RecordedEntry(StrictModel):
    id: RunId
    incident: Incident
    recorded_at: UtcTime


class RecordedIndex(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    mode: Literal["recorded"] = "recorded"
    runs: Annotated[tuple[RecordedEntry, ...], Field(max_length=50)]


def read_run(client: httpx2.Client, run_id: str) -> RecordedRun:
    """Read everything through the API's own schemas, so nothing else gets in."""
    try:
        run = Run.model_validate_json(_get(client, f"/runs/{run_id}"))
        if run.state is not RunState.COMPLETED or run.answer is None:
            raise ExportError(f"the run is {run.state.value}, not completed")
        listed = Incidents.model_validate_json(_get(client, "/incidents"))
        events: list[NumberedEvent] = []
        for _ in range(MAX_PAGES):
            after = events[-1].number if events else 0
            page = RunEvents.model_validate_json(
                _get(client, f"/runs/{run_id}/events?after={after}")
            )
            events += page.events
            if not page.more:
                break
        else:
            raise ExportError("the run has too many events")
        [incident] = [i for i in listed.incidents if i.id == run.incident_id]
        return RecordedRun(
            recorded_at=run.finished_at or datetime.now(UTC),
            incident=incident,
            run=run,
            events=tuple(events),
        )
    except ValidationError as error:
        fields = {".".join(map(str, item["loc"])) for item in error.errors()}
        raise ExportError(f"an answer doesn't match its schema: {fields}") from None
    except ValueError:
        raise ExportError("its incident is no longer on the site") from None


def save(recorded: RecordedRun, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{recorded.run.id}.json"
    path.write_text(_text(recorded), encoding="utf-8")
    index = folder / INDEX
    known = (
        RecordedIndex.model_validate_json(index.read_bytes()).runs
        if index.exists()
        else ()
    )
    entry = RecordedEntry(
        id=recorded.run.id,
        incident=recorded.incident,
        recorded_at=recorded.recorded_at,
    )
    others = tuple(item for item in known if item.id != entry.id)
    index.write_text(_text(RecordedIndex(runs=(*others, entry))), encoding="utf-8")
    return path


def _text(content: StrictModel) -> str:
    data = content.model_dump(mode="json", by_alias=True)
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


def _get(client: httpx2.Client, path: str) -> bytes:
    try:
        answer = client.get(f"/api/v1{path}")
    except httpx2.HTTPError as error:
        raise ExportError(f"the site didn't answer: {type(error).__name__}") from None
    if answer.status_code != 200:
        raise ExportError(f"the site answered {answer.status_code}")
    return answer.content


def check_place(site: str, folder: Path) -> None:
    """`make dev` uses a script in place of a model. That is no run to show anybody."""
    parts = urlsplit(site)
    if parts.path or parts.query or not parts.hostname:
        raise ExportError("SITE must look like https://example.org")
    if parts.scheme != "https" and folder.resolve().is_relative_to(ROOT / "apps"):
        raise ExportError("only runs of the real site may be shown on it")


def run_id(text: str) -> str:
    if not re.fullmatch(r"run_[0-9a-f]{32}", text):
        raise argparse.ArgumentTypeError("must be the ID of a run")
    return text


def main(arguments: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="export_run")
    parser.add_argument("site")
    parser.add_argument("run", type=run_id)
    parser.add_argument("--folder", type=Path, default=PUBLIC)
    options = parser.parse_args(arguments)
    check_place(options.site, options.folder)
    with httpx2.Client(
        base_url=options.site, timeout=TIMEOUT_S, follow_redirects=False
    ) as client:
        path = save(read_run(client, options.run), options.folder)
    print(f"wrote {path}. Look through it before you commit it.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except ExportError as error:
        print(f"export-run: {error}", file=sys.stderr)
        sys.exit(1)
