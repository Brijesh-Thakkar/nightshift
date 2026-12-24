"""Get the bundle of an incident, and trust none of it before its hash is right.

The image holds the SHA-256 of each manifest that may be used, and a manifest holds the
SHA-256 of every other file. So whoever controls the host, the network or the database
can't change what the agent sees. Labels are never published there.
"""

import hashlib
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Protocol, Self
from urllib.parse import urlsplit

import httpx2
from pydantic import Field, ValidationError, model_validator

from nightshift_core.manifest import Manifest
from nightshift_core.model import IncidentId, Sha256, StrictModel

PINS = Path(__file__).with_name("bundles.json")
# Fixed here, so no setting, visitor or incident can choose another place.
RELEASES = "https://github.com/Brijesh-Thakkar/nightshift/releases/download"
RELEASE_FILES = "release-assets.githubusercontent.com"
# The same as in the module that opens a bundle. The worker may not import that one,
# because it also leads to raw text. tests/test_worker_bundles.py compares them.
MANIFEST = "manifest.json"
MAX_JSON_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 15 * 1024 * 1024
TIMEOUT_S = 10.0  # Without any byte.
FILE_TIMEOUT_S = 30.0  # For a whole file.


class Pins(StrictModel):
    """bundles.json: the release with the files, and the hash of each manifest."""

    release: Annotated[str, Field(pattern=r"^bundles-[0-9]{1,4}$")] | None
    incidents: dict[IncidentId, Sha256]

    @model_validator(mode="after")
    def _incidents_need_a_release(self) -> Self:
        if self.incidents and self.release is None:
            raise ValueError("incidents without a release")
        return self


class BundleDamaged(Exception):
    """The bundle isn't the pinned one. Trying again wouldn't help."""


class BundleUnavailable(Exception):
    """The host didn't answer. It may later."""


class BundleSource(Protocol):
    def fetch(self, incident_id: str, manifest_sha256: str, into: Path) -> Path:
        """Return a folder with the checked files, named after the incident."""
        ...


def read_pins(path: Path = PINS) -> Pins:
    return Pins.model_validate_json(path.read_bytes())


@contextmanager
def checked_bundle(
    source: BundleSource, pins: Pins, incident_id: str, manifest_sha256: str
) -> Iterator[Path]:
    """Yield the folder of a bundle, which is deleted afterwards."""
    if pins.incidents.get(incident_id) != manifest_sha256:
        raise BundleDamaged("the incident isn't pinned with this hash")
    with TemporaryDirectory(prefix="nightshift-") as folder:
        yield source.fetch(incident_id, manifest_sha256, Path(folder))


class FolderSource:
    """Bundles in a local folder, for development and tests."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def fetch(self, incident_id: str, manifest_sha256: str, into: Path) -> Path:
        def read(name: str, limit: int) -> bytes:
            try:
                with (self._root / incident_id / name).open("rb") as file:
                    return file.read(limit + 1)
            except OSError:
                raise BundleDamaged(f"{name} is missing") from None

        return _fetch(read, incident_id, manifest_sha256, into)


class ReleaseSource:
    """Bundles from the releases of our own repository, and from nowhere else (SEC-17).

    Nothing but this code chooses the address. A release costs nothing to host, unlike
    a storage bucket, which needs a bank card (docs/adr/0012-runs.md).
    """

    def __init__(
        self, release: str, transport: httpx2.BaseTransport | None = None
    ) -> None:
        self._release = release
        self._transport = transport

    def fetch(self, incident_id: str, manifest_sha256: str, into: Path) -> Path:
        with httpx2.Client(
            timeout=TIMEOUT_S,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:

            def read(name: str, limit: int) -> bytes:
                file = asset_name(incident_id, name)
                url = f"{RELEASES}/{self._release}/{file}"
                return _get(client, url, limit)

            return _fetch(read, incident_id, manifest_sha256, into)


def asset_name(incident_id: str, name: str) -> str:
    """A release has no folders, so the incident is part of each file's name."""
    return f"{incident_id}.{name}"


def _get(client: httpx2.Client, url: str, limit: int) -> bytes:
    """GitHub answers with one redirect to its host for files. No other is followed."""
    deadline = time.monotonic() + FILE_TIMEOUT_S
    try:
        with client.stream("GET", url) as response:
            if response.status_code != 302:
                return _read(response, limit, deadline)
            target = _allowed(response.headers.get("Location", ""))
        with client.stream("GET", target) as response:
            return _read(response, limit, deadline)
    except httpx2.HTTPError as error:
        raise BundleUnavailable(type(error).__name__) from None


def _allowed(location: str) -> str:
    """The address holds a short-lived signature, so it is never logged."""
    try:
        parts = urlsplit(location)
        port = parts.port
    except ValueError:
        raise BundleDamaged("a redirect to nowhere") from None
    if (parts.scheme, parts.netloc, port) != ("https", RELEASE_FILES, None):
        raise BundleDamaged("a redirect to another host")
    return location


def _read(response: httpx2.Response, limit: int, deadline: float) -> bytes:
    """Read at most one chunk more than the limit, whatever the host claims."""
    status = response.status_code
    if status == 429 or status >= 500:
        raise BundleUnavailable(f"HTTP {status}")
    if status != 200:
        raise BundleDamaged(f"HTTP {status}")
    body = bytearray()
    for chunk in response.iter_bytes():
        body += chunk
        if len(body) > limit:
            break
        if time.monotonic() > deadline:
            raise BundleUnavailable("too slow")
    return bytes(body)


class _Read(Protocol):
    def __call__(self, name: str, limit: int) -> bytes: ...


def _fetch(read: _Read, incident_id: str, manifest_sha256: str, into: Path) -> Path:
    folder = into / incident_id
    folder.mkdir()
    content = read(MANIFEST, MAX_JSON_BYTES)
    _check(MANIFEST, content, manifest_sha256)
    try:
        manifest = Manifest.model_validate_json(content)
    except ValidationError:
        raise BundleDamaged("the manifest doesn't match its schema") from None
    if manifest.incident_id != incident_id:
        raise BundleDamaged("the manifest is for another incident")
    if sum(entry.size_bytes for entry in manifest.files.values()) > MAX_BUNDLE_BYTES:
        raise BundleDamaged("the bundle is too large")
    (folder / MANIFEST).write_bytes(content)
    for name, entry in manifest.files.items():
        content = read(name.value, entry.size_bytes)
        _check(name.value, content, entry.sha256)
        (folder / name.value).write_bytes(content)
    return folder


def _check(name: str, content: bytes, expected: str) -> None:
    if hashlib.sha256(content).hexdigest() != expected:
        raise BundleDamaged(f"{name} doesn't match its SHA-256")


def pins_text(pins: Pins) -> str:
    """The content of bundles.json."""
    return json.dumps(pins.model_dump(), indent=2, sort_keys=True) + "\n"
