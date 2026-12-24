"""The download of recorded incidents, with a stand-in for `gh`."""

import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from bundles_get import DownloadError, get
from test_incident import World, plan_of, recording

from incident import record
from nightshift_core.label import IncidentKind
from nightshift_evals.dataset import Split, load_split


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """What gh makes of a run with one accepted and one rejected incident."""
    folder = tmp_path_factory.mktemp("made")
    good = World(plan_of(IncidentKind.SINGLE))
    bad = World(plan_of(IncidentKind.COMPOUND))
    bad.success = 99.5
    for number, world in enumerate((good, bad)):
        out = folder / f"out-{number}"
        outcome = record(recording(world, out))
        place = out / "private" / "outcomes" / f"{number}.json"
        place.parent.mkdir(parents=True)
        place.write_text(outcome.model_dump_json(), encoding="utf-8")
        (out / "private").rename(folder / f"label-{number}")
        if (out / "bundles").exists():
            (out / "bundles").rename(folder / f"bundle-{number}")
        shutil.rmtree(out)
    return folder


def fetch(
    made: Path, edit: Callable[[Path], object] = lambda _: None
) -> Callable[[str, Path], None]:
    def run(run_id: str, folder: Path) -> None:
        assert run_id == "77"
        shutil.copytree(made, folder, dirs_exist_ok=True)
        edit(folder)

    return run


def test_a_run_becomes_a_split_that_the_scoring_can_load(
    made: Path, tmp_path: Path
) -> None:
    root = tmp_path / "bundles"
    text = get("77", root, fetch(made))
    assert text.startswith("1 incidents") and "1 were rejected" in text
    assert len(load_split(root, Split.DEV).items) == 1
    [refused] = (root / "rejected").iterdir()
    assert refused.name.startswith("77-")
    assert sorted(path.name for path in root.iterdir()) == ["dev", "rejected"]
    with pytest.raises(DownloadError, match="there already"):
        get("77", root, fetch(made))


def raw_place(folder: Path) -> Path:
    """Where the raw answers of the rejected incident are in the download."""
    outcome = json.loads(only(folder, "label-1/outcomes/*").read_text(encoding="utf-8"))
    place = folder / f"raw-{outcome['number']}" / f"{outcome['number']}.zip"
    place.parent.mkdir()
    return place


def test_raw_answers_get_a_place_of_their_own(made: Path, tmp_path: Path) -> None:
    root = tmp_path / "bundles"
    text = get("77", root, fetch(made, lambda f: raw_place(f).write_bytes(b"raw")))
    [stored] = (root / "raw").iterdir()
    assert stored.read_bytes() == b"raw" and stored.name.startswith("77-")
    assert f"make lab-replay RAW=bundles/raw/{stored.name}" in text


def test_a_raw_file_that_is_too_large_or_a_link_is_refused(
    made: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edits: list[Callable[[Path], object]] = [
        lambda f: raw_place(f).symlink_to("/etc/hostname"),
        lambda f: raw_place(f).write_bytes(b"raw"),
        lambda f: raw_place(f),
    ]
    monkeypatch.setattr("bundles_get.MAX_RAW_BYTES", 2)
    for edit in edits:
        with pytest.raises(DownloadError, match=r"zip"):
            get("77", tmp_path / "bundles", fetch(made, edit))


def only(folder: Path, pattern: str) -> Path:
    [path] = folder.glob(pattern)
    return path


def damage(pattern: str) -> Callable[[Path], None]:
    def edit(folder: Path) -> None:
        path = only(folder, pattern)
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 1
        path.write_bytes(data)

    return edit


def swap_the_label(folder: Path) -> None:
    path = only(folder, "label-0/labels/*")
    label = json.loads(path.read_text(encoding="utf-8"))
    label["seed"] += 1
    path.write_text(json.dumps(label), encoding="utf-8")


def rehash_an_edited_file(folder: Path) -> None:
    """Change a file and its hash in the manifest. The outcome still has the old one."""
    alert = only(folder, "bundle-0/*/alert.json")
    old = hashlib.sha256(alert.read_bytes()).hexdigest()
    alert.write_bytes(alert.read_bytes().replace(b"Checkout", b"checkout", 1))
    manifest = alert.parent / "manifest.json"
    new = hashlib.sha256(alert.read_bytes()).hexdigest()
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace(old, new), encoding="utf-8")


def put_a_link(folder: Path) -> None:
    path = only(folder, "label-0/labels/*")
    path.unlink()
    path.symlink_to("/etc/hostname")


@pytest.mark.parametrize(
    "edit",
    [
        damage("bundle-0/*/logs.parquet"),
        damage("bundle-0/*/manifest.json"),
        rehash_an_edited_file,
        swap_the_label,
        put_a_link,
        lambda folder: shutil.rmtree(folder / "bundle-0"),
        lambda folder: shutil.rmtree(folder / "label-0"),
        lambda folder: shutil.rmtree(folder / "label-0" / "labels"),
        lambda folder: (only(folder, "bundle-0/*") / "label.json").write_text("{}"),
    ],
)
def test_nothing_is_stored_if_anything_is_wrong(
    edit: Callable[[Path], object], made: Path, tmp_path: Path
) -> None:
    root = tmp_path / "bundles"
    with pytest.raises(DownloadError):
        get("77", root, fetch(made, edit))
    assert list(root.iterdir()) == []


def test_the_run_must_be_a_number(tmp_path: Path) -> None:
    with pytest.raises(DownloadError, match="number"):
        get("--help", tmp_path / "bundles")
