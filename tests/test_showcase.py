"""What gets published about the chosen incidents, and what never does."""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest
import showcase
from bundle_builder import example
from local_postgres import ROOT
from scoring_cases import incident
from showcase import ShowcaseError, load_showcase, public_answer, write_release

from nightshift_core.label import Label
from nightshift_evals.fault_catalogue import FAULTS
from nightshift_worker.bundles import (
    RELEASE_FILES,
    RELEASES,
    ReleaseSource,
    checked_bundle,
    read_pins,
)

SECRET_SEED = 987654321


def label(case: int) -> Label:
    found = incident(
        case, [("F14", "inventory")], [["inventory", "checkout", "gateway"]]
    ).label
    return found.model_copy(update={"seed": SECRET_SEED})


@pytest.fixture
def chosen(tmp_path: Path) -> Callable[..., Path]:
    """Write a development split with two incidents, and a list that chooses some."""
    dev = tmp_path / "bundles" / "dev"
    (dev / "labels").mkdir(parents=True)
    for case in (1, 2):
        folder = example(f"inc_{case:04}").write(dev)
        (dev / "labels" / f"{folder.name}.json").write_text(
            label(case).model_dump_json()
        )

    def choose(*ids: str) -> Path:
        path = tmp_path / "showcase.json"
        entries = [{"id": name, "difficulty": "hard"} for name in ids]
        path.write_text(json.dumps({"incidents": entries}))
        return path

    return choose


def test_the_committed_list_and_the_pins_fit_together() -> None:
    listed = json.loads(showcase.SHOWCASE.read_text(encoding="utf-8"))["incidents"]
    assert {entry["id"] for entry in listed} == set(read_pins().incidents)


def test_every_fault_has_a_description() -> None:
    assert set(showcase.DESCRIPTIONS) == set(FAULTS)
    prd = (ROOT / "docs" / "PRD.md").read_text(encoding="utf-8")
    for fault_id, text in showcase.DESCRIPTIONS.items():
        family = FAULTS[fault_id].family.value
        rows = [x for x in prd.splitlines() if x.startswith(f"| {fault_id}")]
        assert any(family in row.lower() and text in row for row in rows), fault_id


def test_the_answer_says_no_more_than_it_must() -> None:
    text = public_answer(label(1)).model_dump_json()
    assert "inventory" in text
    assert "New version runs one query per item" in text
    for private in (str(SECRET_SEED), "seed", "severity", "decoy", "impact", "F14"):
        assert private not in text


def test_a_release_can_be_used_by_the_worker(
    tmp_path: Path, chosen: Callable[..., Path]
) -> None:
    items = load_showcase(chosen("inc_0002", "inc_0001"), tmp_path / "bundles")
    assert [item.id for item in items] == ["inc_0002", "inc_0001"]
    pins = tmp_path / "bundles.json"
    folder = write_release("bundles-7", items, tmp_path / "dist", pins)

    names = {path.name for path in folder.iterdir()}
    assert len(names) == 2 * 8 + 1
    assert not any("label" in name for name in names)
    for path in folder.iterdir():
        assert str(SECRET_SEED).encode() not in path.read_bytes()
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ")
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest

    def github(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.startswith(f"{RELEASES}/bundles-7/"):
            name = url.rpartition("/")[2]
            return httpx2.Response(
                302, headers={"Location": f"https://{RELEASE_FILES}/{name}"}
            )
        return httpx2.Response(
            200, content=(folder / request.url.path[1:]).read_bytes()
        )

    found = read_pins(pins)
    assert found.release == "bundles-7"
    source = ReleaseSource("bundles-7", httpx2.MockTransport(github))
    for item in items:
        with checked_bundle(source, found, item.id, item.manifest_sha256) as bundle:
            assert (bundle / "alert.json").is_file()

    with pytest.raises(ShowcaseError, match="never changes"):
        write_release("bundles-7", items, tmp_path / "dist", pins)


def test_only_the_development_split_is_ever_read(
    tmp_path: Path, chosen: Callable[..., Path]
) -> None:
    """Published test incidents could never be used for a fair test again."""
    bundles = tmp_path / "bundles"
    (bundles / "dev").rename(bundles / "test")
    with pytest.raises(ShowcaseError, match="no incidents in"):
        load_showcase(chosen("inc_0001"), bundles)


def test_bad_choices_are_refused(tmp_path: Path, chosen: Callable[..., Path]) -> None:
    bundles = tmp_path / "bundles"
    for ids, message in (
        ((), "no incident is chosen"),
        (("inc_0001", "inc_0001"), "listed twice"),
        (("inc_0009",), "not in the development split"),
    ):
        with pytest.raises(ShowcaseError, match=message):
            load_showcase(chosen(*ids), bundles)
    (bundles / "dev" / "inc_0001" / "logs.parquet").write_bytes(b"changed")
    with pytest.raises(ShowcaseError):
        load_showcase(chosen("inc_0001"), bundles)
