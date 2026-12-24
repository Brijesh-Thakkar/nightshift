"""A bundle is used only if every byte is the pinned one (OPS-07)."""

from pathlib import Path

import httpx2
import pytest
from worker_script import write_incident

from nightshift_telemetry import bundle as raw_bundle
from nightshift_telemetry.toolbox import open_replay
from nightshift_worker import bundles
from nightshift_worker.bundles import (
    PINS,
    RELEASES,
    BundleDamaged,
    BundleSource,
    BundleUnavailable,
    FolderSource,
    Pins,
    ReleaseSource,
    checked_bundle,
    read_pins,
)
from nightshift_worker.investigation import opened

FILES = "https://release-assets.githubusercontent.com"
DAMAGE = "0" * 64


def pinned(incidents: dict[str, str]) -> Pins:
    return Pins(release="bundles-1", incidents=incidents)


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    return write_incident(tmp_path_factory.mktemp("bundles"))


def host(folder: Path, asked: list[str] | None = None) -> ReleaseSource:
    """GitHub as it answers today: a redirect with a signed address, then the file."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if asked is not None:
            asked.append(url)
        prefix = f"{RELEASES}/bundles-1/{folder.name}."
        if url.startswith(prefix):
            target = f"{FILES}/{url.removeprefix(prefix)}?sig=secret"
            return httpx2.Response(302, headers={"Location": target})
        assert url.startswith(FILES)
        return httpx2.Response(
            200, content=(folder / request.url.path.lstrip("/")).read_bytes()
        )

    return ReleaseSource("bundles-1", httpx2.MockTransport(answer))


def test_both_sources_give_a_usable_bundle(
    recorded: tuple[Path, dict[str, str]],
) -> None:
    folder, pins = recorded
    [(incident_id, digest)] = pins.items()
    asked: list[str] = []
    sources: list[BundleSource] = [
        FolderSource(folder.parent),
        host(folder, asked),
    ]
    for source in sources:
        with checked_bundle(source, pinned(pins), incident_id, digest) as found:
            with open_replay(found) as toolbox:
                assert not toolbox.call("get_alert_context", {}).is_error
        assert not found.exists()
    assert len(asked) == 16
    assert asked[0] == (
        "https://github.com/Brijesh-Thakkar/nightshift/releases/download/bundles-1/"
        "inc_0001.manifest.json"
    )


@pytest.mark.parametrize("name", ["manifest.json", "alert.json", "logs.parquet"])
def test_a_changed_byte_is_refused(tmp_path: Path, name: str) -> None:
    folder, pins = write_incident(tmp_path)
    [(incident_id, digest)] = pins.items()
    content = bytearray((folder / name).read_bytes())
    content[len(content) // 2] ^= 1
    (folder / name).write_bytes(content)
    for source in (FolderSource(tmp_path), host(folder)):
        with (
            pytest.raises(BundleDamaged, match=name),
            checked_bundle(source, pinned(pins), incident_id, digest),
        ):
            pytest.fail("a damaged bundle was opened")


def test_only_pinned_incidents_are_fetched() -> None:
    source = ReleaseSource(
        "bundles-1", httpx2.MockTransport(lambda _: pytest.fail("asked"))
    )
    for pins in ({}, {"inc_0001": "cd" * 32}, {"inc_0002": "ab" * 32}):
        with (
            pytest.raises(BundleDamaged, match="pinned"),
            checked_bundle(source, pinned(pins), "inc_0001", "ab" * 32),
        ):
            pytest.fail("an unknown bundle was opened")


@pytest.mark.parametrize(
    ("status", "error"),
    [(404, BundleDamaged), (301, BundleDamaged), (503, BundleUnavailable),
     (429, BundleUnavailable)],
)  # fmt: skip
def test_only_outages_are_tried_again(status: int, error: type[Exception]) -> None:
    headers = {"Location": "https://evil.example.test/"}
    source = ReleaseSource(
        "bundles-1",
        httpx2.MockTransport(lambda _: httpx2.Response(status, headers=headers)),
    )
    with (
        pytest.raises(error),
        checked_bundle(source, pinned({"inc_0001": "ab" * 32}), "inc_0001", "ab" * 32),
    ):
        pytest.fail("opened")


@pytest.mark.parametrize(
    "location",
    [
        "",
        "/elsewhere",
        "https://evil.example.test/x",
        "http://release-assets.githubusercontent.com/x",
        "https://release-assets.githubusercontent.com.evil.example.test/x",
        "https://release-assets.githubusercontent.com:8443/x",
        "https://release-assets.githubusercontent.com:x/x",
        "https://user@release-assets.githubusercontent.com/x",
        "https://evil.example.test\\@release-assets.githubusercontent.com/x",
        "http://169.254.169.254/",
    ],
)
def test_only_githubs_file_host_is_followed(tmp_path: Path, location: str) -> None:
    asked: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.host)
        return httpx2.Response(302, headers={"Location": location})

    source = ReleaseSource("bundles-1", httpx2.MockTransport(answer))
    with pytest.raises(BundleDamaged, match="redirect"):
        source.fetch("inc_0001", "ab" * 32, tmp_path)
    assert asked == ["github.com"]


def test_a_second_redirect_is_refused_and_not_shown(tmp_path: Path) -> None:
    asked: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.host)
        location = {"Location": f"{FILES}/x?sig=secret"}
        return httpx2.Response(302, headers=location)

    source = ReleaseSource("bundles-1", httpx2.MockTransport(answer))
    with pytest.raises(BundleDamaged) as caught:
        source.fetch("inc_0001", "ab" * 32, tmp_path)
    assert len(asked) == 2
    assert "sig" not in str(caught.value)


def test_a_file_has_a_total_time_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bundles, "FILE_TIMEOUT_S", -1.0)
    source = ReleaseSource(
        "bundles-1", httpx2.MockTransport(lambda _: httpx2.Response(200, content=b"x"))
    )
    with pytest.raises(BundleUnavailable, match="too slow"):
        source.fetch("inc_0001", "ab" * 32, tmp_path)


def test_a_huge_answer_is_cut(tmp_path: Path) -> None:
    """The host sends without an end. Reading stops soon after the limit."""
    sent = [0]

    def endless() -> object:
        while True:
            sent[0] += 65_536
            assert sent[0] < 10_000_000
            yield b"x" * 65_536

    source = ReleaseSource(
        "bundles-1",
        httpx2.MockTransport(lambda _: httpx2.Response(200, content=endless())),  # type: ignore[arg-type]
    )
    with pytest.raises(BundleDamaged):
        source.fetch("inc_0001", "ab" * 32, tmp_path)


def test_the_copied_limits_are_the_real_ones() -> None:
    for name in ("MANIFEST", "MAX_JSON_BYTES", "MAX_BUNDLE_BYTES"):
        assert getattr(bundles, name) == getattr(raw_bundle, name)


def test_a_bundle_that_does_not_open_is_damaged(tmp_path: Path) -> None:
    """Its hashes can be right and its content still wrong."""
    folder, _ = write_incident(tmp_path)
    (folder / "logs.parquet").write_bytes(b"text of an attacker")
    with pytest.raises(BundleDamaged) as caught, opened(folder):
        pytest.fail("it opened")
    assert str(caught.value) == "BundleError"


def test_a_failure_during_the_run_is_not_blamed_on_the_bundle(tmp_path: Path) -> None:
    folder, _ = write_incident(tmp_path)
    with pytest.raises(LookupError), opened(folder):
        raise LookupError


def test_the_built_in_pins_are_valid() -> None:
    assert isinstance(read_pins(PINS), Pins)
    with pytest.raises(ValueError, match="without a release"):
        Pins(release=None, incidents={"inc_0001": DAMAGE})
