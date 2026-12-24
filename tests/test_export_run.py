"""Recorded runs: only finished ones, only what is public, and always marked."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import export_run
import httpx2
import pytest
from export_run import ExportError, RecordedIndex, check_place, read_run, save
from run_rows import ALERT, ANSWER, INCIDENT

RUN_ID = f"run_{'0' * 31}1"
TIME = "2026-12-21T10:07:00Z"
SITE = "https://nightshift.example.test"


def site(**changes: Any) -> httpx2.Client:  # noqa: ANN401
    """A site with one finished run, whose events come in two pages."""
    run = {
        "id": RUN_ID,
        "incident_id": INCIDENT,
        "state": "completed",
        "reason": None,
        "model": "gemini-3.5-flash-lite",
        "created_at": TIME,
        "started_at": TIME,
        "finished_at": TIME,
        "result": None,
        "answer": ANSWER,
        **changes,
    }
    incident = {"id": INCIDENT, "difficulty": "easy", "alert": ALERT}
    event = {"kind": "answer_checked", "passed": True, "reasons": []}

    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/api/v1")
        after = int(request.url.params.get("after", 0))
        numbered = {"number": after + 1, "at": TIME, "event": event}
        found = {
            f"/runs/{RUN_ID}": run,
            "/incidents": {"live": "off", "notice": None, "incidents": [incident]},
            f"/runs/{RUN_ID}/events": {
                "state": "completed", "events": [numbered], "more": after == 0,
            },
        }  # fmt: skip
        return httpx2.Response(200 if path in found else 404, json=found.get(path))

    return httpx2.Client(base_url=SITE, transport=httpx2.MockTransport(answer))


def test_a_saved_run_says_that_it_is_recorded(tmp_path: Path) -> None:
    recorded = read_run(site(), RUN_ID)
    assert [event.number for event in recorded.events] == [1, 2]
    for _ in range(2):  # Saving it again changes nothing.
        path = save(recorded, tmp_path)
        content = json.loads(path.read_text(encoding="utf-8"))
        assert content["mode"] == "recorded"
        assert content["run"]["answer"]["kind"] == "single"
        index = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
        assert index["mode"] == "recorded"
        assert [entry["id"] for entry in index["runs"]] == [RUN_ID]


REFUSED: dict[str, Callable[[], httpx2.Client]] = {
    "is running": lambda: site(state="running", answer=None, finished_at=None),
    "is failed": lambda: site(state="failed", reason="internal"),
    "no longer on the site": lambda: site(incident_id="inc_0009"),
    "doesn't match its schema": lambda: site(prompt="internal text"),
}


@pytest.mark.parametrize("message", REFUSED)
def test_anything_else_is_refused(message: str) -> None:
    with pytest.raises(ExportError, match=message) as caught:
        read_run(REFUSED[message](), RUN_ID)
    assert "internal text" not in str(caught.value)


def test_a_missing_run_is_refused() -> None:
    with pytest.raises(ExportError, match="404"):
        read_run(site(), f"run_{'9' * 32}")


@pytest.mark.parametrize("place", ["http://127.0.0.1:8787", f"{SITE}/x", "nonsense"])
def test_only_runs_of_the_real_site_are_shown_on_it(place: str) -> None:
    """`make dev` uses a script, and its run would look like a real investigation."""
    with pytest.raises(ExportError):
        check_place(place, export_run.PUBLIC)
    check_place(SITE, export_run.PUBLIC)


def test_every_committed_recording_is_valid_and_listed() -> None:
    folder = export_run.PUBLIC
    index = RecordedIndex.model_validate_json((folder / "index.json").read_bytes())
    files = {path.stem for path in folder.glob("run_*.json")}
    assert files == {entry.id for entry in index.runs}
    for name in files:
        content = (folder / f"{name}.json").read_bytes()
        found = export_run.RecordedRun.model_validate_json(content)
        assert found.run.model is not None and not found.run.model.startswith("fake")
