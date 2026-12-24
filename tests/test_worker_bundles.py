"""A bundle is used only if every byte is the pinned one (OPS-07)."""

from pathlib import Path

import httpx2
import pytest
from worker_script import write_incident

from nightshift_telemetry.toolbox import open_replay
from nightshift_worker.bundles import (
    PINS,
    BundleDamaged,
    BundleSource,
    BundleUnavailable,
    FolderSource,
    HttpSource,
    checked_bundle,
    read_pins,
)

HOST = "https://bundles.example.test"


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    return write_incident(tmp_path_factory.mktemp("bundles"))


def host(folder: Path, digest: str, asked: list[str] | None = None) -> HttpSource:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if asked is not None:
            asked.append(str(request.url))
        prefix = f"/bundles/{digest}/"
        assert request.url.path.startswith(prefix)
        path = folder / request.url.path.removeprefix(prefix)
        return httpx2.Response(200, content=path.read_bytes())

    return HttpSource(HOST, httpx2.MockTransport(answer))


def test_both_sources_give_a_usable_bundle(
    recorded: tuple[Path, dict[str, str]],
) -> None:
    folder, pins = recorded
    [(incident_id, digest)] = pins.items()
    asked: list[str] = []
    sources: list[BundleSource] = [
        FolderSource(folder.parent),
        host(folder, digest, asked),
    ]
    for source in sources:
        with checked_bundle(source, pins, incident_id, digest) as found:
            with open_replay(found) as toolbox:
                assert not toolbox.call("get_alert_context", {}).is_error
        assert not found.exists()
    assert len(asked) == 8
    assert all(url.startswith(f"{HOST}/bundles/{digest}/") for url in asked)


@pytest.mark.parametrize("name", ["manifest.json", "alert.json", "logs.parquet"])
def test_a_changed_byte_is_refused(tmp_path: Path, name: str) -> None:
    folder, pins = write_incident(tmp_path)
    [(incident_id, digest)] = pins.items()
    content = bytearray((folder / name).read_bytes())
    content[len(content) // 2] ^= 1
    (folder / name).write_bytes(content)
    for source in (FolderSource(tmp_path), host(folder, digest)):
        with (
            pytest.raises(BundleDamaged, match=name),
            checked_bundle(source, pins, incident_id, digest),
        ):
            pytest.fail("a damaged bundle was opened")


def test_only_pinned_incidents_are_fetched() -> None:
    source = HttpSource(HOST, httpx2.MockTransport(lambda _: pytest.fail("asked")))
    for pins in ({}, {"inc_0001": "cd" * 32}, {"inc_0002": "ab" * 32}):
        with (
            pytest.raises(BundleDamaged, match="pinned"),
            checked_bundle(source, pins, "inc_0001", "ab" * 32),
        ):
            pytest.fail("an unknown bundle was opened")


@pytest.mark.parametrize(
    ("status", "error"),
    [(404, BundleDamaged), (302, BundleDamaged), (503, BundleUnavailable),
     (429, BundleUnavailable)],
)  # fmt: skip
def test_only_outages_are_tried_again(status: int, error: type[Exception]) -> None:
    headers = {"Location": "https://evil.example.test/"}
    source = HttpSource(
        HOST, httpx2.MockTransport(lambda _: httpx2.Response(status, headers=headers))
    )
    with (
        pytest.raises(error),
        checked_bundle(source, {"inc_0001": "ab" * 32}, "inc_0001", "ab" * 32),
    ):
        pytest.fail("opened")


def test_a_huge_answer_is_cut(tmp_path: Path) -> None:
    """The host sends without an end. Reading stops soon after the limit."""
    sent = [0]

    def endless() -> object:
        while True:
            sent[0] += 65_536
            assert sent[0] < 10_000_000
            yield b"x" * 65_536

    source = HttpSource(
        HOST,
        httpx2.MockTransport(lambda _: httpx2.Response(200, content=endless())),  # type: ignore[arg-type]
    )
    with pytest.raises(BundleDamaged):
        source.fetch("inc_0001", "ab" * 32, tmp_path)


def test_the_built_in_pins_are_valid() -> None:
    assert isinstance(read_pins(PINS), dict)
