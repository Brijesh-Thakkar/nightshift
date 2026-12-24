"""What is kept of a failed recording, and its repetition without a cluster."""

import json
import zipfile
from base64 import b64encode
from pathlib import Path

import pytest
from test_incident import World, recording

import incident
import raw_answers
from incident import replay
from kubectl import LabError
from nightshift_faults.plan import Split, make_plan
from nightshift_recorder import export
from nightshift_recorder.metrics import METRICS, Metric
from nightshift_recorder.outcome import Outcome, Reason
from nightshift_telemetry.bundle import open_bundle
from raw_answers import PASSWORD, RawError, Saved

SECRET = "first-password"  # noqa: S105  (the stand-in's password)


def failed(tmp_path: Path, split: Split = Split.PILOT, **more: object) -> World:
    world = World(make_plan(split, 1, 0))
    world.log_labels = {"new_name": "1"}
    for name, value in more.items():
        setattr(world, name, value)
    outcome = incident.record(recording(world, tmp_path))
    assert outcome.reason is not None
    return world


def raw_file(tmp_path: Path) -> Path:
    return tmp_path / "raw" / "0.zip"


def everything(path: Path) -> str:
    with zipfile.ZipFile(path) as file:
        assert file.testzip() is None
        return "\n".join(file.read(name).decode() for name in file.namelist())


def test_a_crash_can_be_repeated_and_fixed_without_a_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    failed(tmp_path)
    again = replay(raw_file(tmp_path), tmp_path / "again")
    assert again.reason is Reason.CRASHED and "new_name" in again.detail

    # This is the fix that the first run needed.
    known = "nightshift_recorder.export.NOT_FIELDS"
    monkeypatch.setattr(known, {*export.NOT_FIELDS, "new_name"})
    capsys.readouterr()
    fixed = replay(raw_file(tmp_path), tmp_path / "fixed")
    assert fixed.accepted, fixed.detail
    assert "the recording itself failed" in capsys.readouterr().out
    with open_bundle(tmp_path / "fixed" / "bundles" / str(fixed.incident_id)) as bundle:
        assert bundle.spans() and bundle.logs()


@pytest.mark.parametrize("split", [Split.DEV, Split.VALIDATION])
def test_nothing_is_kept_of_the_dataset(split: Split, tmp_path: Path) -> None:
    failed(tmp_path, split)
    assert not (tmp_path / "raw").exists()


def test_nothing_is_kept_of_an_accepted_incident(tmp_path: Path) -> None:
    world = World(make_plan(Split.PILOT, 1, 0))
    assert incident.record(recording(world, tmp_path)).accepted
    assert not (tmp_path / "raw").exists()


def test_nothing_is_kept_of_a_failure_before_the_recording(tmp_path: Path) -> None:
    failed(tmp_path, broken="prepare")
    assert not (tmp_path / "raw").exists()


def test_a_rejected_incident_is_kept_too(tmp_path: Path) -> None:
    failed(tmp_path, log_labels={}, success=99.9)
    again = replay(raw_file(tmp_path), tmp_path / "again")
    assert again.reason is Reason.NO_ALERT


def test_a_crash_while_recording_keeps_what_there_is(tmp_path: Path) -> None:
    failed(tmp_path, broken="perform")
    with Saved.read(raw_file(tmp_path)) as saved:
        assert saved.facts.step == "Record"
        assert {store for store, _ in saved.index} == {"prometheus", "loki", "jaeger"}


@pytest.mark.parametrize(
    "text",
    [SECRET, "postgresql://shop_cart:another@postgres:5432/shop", f'"{SECRET}\\n"'],
)
def test_a_password_is_never_kept(text: str, tmp_path: Path) -> None:
    failed(tmp_path, log_labels={"user_agent": text, "new_name": "1"})
    kept = everything(raw_file(tmp_path))
    assert SECRET not in kept and "another@" not in kept and PASSWORD in kept


def test_the_repetition_still_finds_where_a_password_was(tmp_path: Path) -> None:
    failed(tmp_path, log_labels={"user_agent": f"x {SECRET}"})
    again = replay(raw_file(tmp_path), tmp_path / "again")
    assert again.reason is Reason.SECRET


def test_without_the_passwords_nothing_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(_: World) -> list[str]:
        raise LabError("no connection")

    monkeypatch.setattr(World, "passwords", refuse)
    failed(tmp_path)
    assert not (tmp_path / "raw").exists()
    assert "The raw answers were not kept" in capsys.readouterr().out


def test_the_file_never_grows_over_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed(tmp_path / "all")
    size = raw_file(tmp_path / "all").stat().st_size
    monkeypatch.setattr(raw_answers, "MAX_BYTES", size // 2)
    failed(tmp_path / "less")
    assert raw_file(tmp_path / "less").stat().st_size <= size // 2
    with Saved.read(raw_file(tmp_path / "less")) as saved:
        assert saved.facts.left_out > 0


def test_a_question_that_nobody_asked_is_never_a_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    failed(tmp_path)
    known = "nightshift_recorder.export.NOT_FIELDS"
    monkeypatch.setattr(known, {*export.NOT_FIELDS, "new_name"})
    changed = Metric("orders", "rate(other_name_total[40s])")
    monkeypatch.setattr(export.read_metrics, "__defaults__", ((*METRICS, changed),))
    with pytest.raises(SystemExit, match="1"):
        incident.main_replay(raw_file(tmp_path), tmp_path / "again")
    text = capsys.readouterr().out
    assert "Accepted." in text and "other_name_total" in text


@pytest.mark.parametrize("content", [b"no zip", None])
def test_a_file_that_is_no_recording_is_refused(
    content: bytes | None, tmp_path: Path
) -> None:
    path = tmp_path / "x.zip"
    if content is None:
        with zipfile.ZipFile(path, "w") as file:
            file.writestr("about.json", json.dumps({"seed": 1}))
    else:
        path.write_bytes(content)
    with pytest.raises(RawError):
        Saved.read(path)


def test_an_outcome_of_a_repetition_has_the_same_numbers(tmp_path: Path) -> None:
    failed(tmp_path)
    again: Outcome = replay(raw_file(tmp_path), tmp_path / "again")
    assert (again.split, again.seed, again.number) == ("pilot", 1, 0)


def test_the_passwords_of_the_services_are_known_too() -> None:
    """A rotated one is only in the service's own Secret, inside an address."""

    class FakeKubectl:
        def find(self, kind: str, name: str, namespace: str) -> object:
            values = {
                "postgres-passwords": {"admin": "one", "catalog": "two"},
                "catalog-database": {"url": "postgresql://shop_catalog:new@postgres/x"},
            }.get(name)
            if values is None:
                return None
            coded = {k: b64encode(v.encode()).decode() for k, v in values.items()}
            return {"data": coded}

    class FakeLab:
        kubectl = FakeKubectl()

    doors = incident.ClusterDoors(FakeLab())  # type: ignore[arg-type]
    assert doors.passwords() == ["one", "two", "new"]
