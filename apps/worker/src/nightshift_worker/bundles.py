"""Get the bundle of an incident, and trust none of it before its hash is right.

The image holds the SHA-256 of each manifest that may be used, and a manifest holds the
SHA-256 of every other file. So whoever controls the host, the network or the database
can't change what the agent sees. Labels aren't on the host at all.
"""

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Protocol

import httpx2
from pydantic import Field, TypeAdapter, ValidationError

from nightshift_core.manifest import Manifest
from nightshift_core.model import IncidentId, Sha256
from nightshift_telemetry.bundle import MANIFEST, MAX_BUNDLE_BYTES, MAX_JSON_BYTES

PINS = Path(__file__).with_name("bundles.json")
TIMEOUT_S = 20.0

_PINS = TypeAdapter(dict[IncidentId, Annotated[Sha256, Field()]])


class BundleDamaged(Exception):
    """The bundle isn't the pinned one. Trying again wouldn't help."""


class BundleUnavailable(Exception):
    """The host didn't answer. It may later."""


class BundleSource(Protocol):
    def fetch(self, incident_id: str, manifest_sha256: str, into: Path) -> Path:
        """Return a folder with the checked files, named after the incident."""
        ...


def read_pins(path: Path = PINS) -> dict[str, str]:
    return _PINS.validate_json(path.read_bytes())


@contextmanager
def checked_bundle(
    source: BundleSource, pins: dict[str, str], incident_id: str, manifest_sha256: str
) -> Iterator[Path]:
    """Yield the folder of a bundle, which is deleted afterwards."""
    if pins.get(incident_id) != manifest_sha256:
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


class HttpSource:
    """Bundles from one fixed host. Nothing else can choose an address (SEC-17)."""

    def __init__(
        self, origin: str, transport: httpx2.BaseTransport | None = None
    ) -> None:
        self._origin = origin
        self._transport = transport

    def fetch(self, incident_id: str, manifest_sha256: str, into: Path) -> Path:
        with httpx2.Client(
            base_url=self._origin,
            timeout=TIMEOUT_S,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:

            def read(name: str, limit: int) -> bytes:
                return _get(client, f"/bundles/{manifest_sha256}/{name}", limit)

            return _fetch(read, incident_id, manifest_sha256, into)


def _get(client: httpx2.Client, path: str, limit: int) -> bytes:
    """Read at most one byte more than the limit, whatever the host claims."""
    body = bytearray()
    try:
        with client.stream("GET", path) as response:
            if response.status_code == 429 or response.status_code >= 500:
                raise BundleUnavailable(f"HTTP {response.status_code}")
            if response.status_code != 200:
                raise BundleDamaged(f"HTTP {response.status_code}")
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > limit:
                    break
    except httpx2.HTTPError as error:
        raise BundleUnavailable(type(error).__name__) from None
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


def pins_text(pins: dict[str, str]) -> str:
    """The content of bundles.json."""
    return json.dumps(dict(sorted(pins.items())), indent=2) + "\n"
