"""Download the incidents of one recording into bundles/, and check every hash.

    make bundles-get RUN_ID=123456789

It asks `gh` for the artifacts, because only a signed-in user can download them. Nothing
reaches bundles/ before everything in the download was checked:

- bundles/<split>/<incident_id>/            the bundle
- bundles/<split>/labels/<incident_id>.json the label
- bundles/rejected/<run>-<number>.json      why an incident was not used
- bundles/raw/<run>-<number>.zip            the raw answers of a trial that failed
"""

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from nightshift_core.label import Label
from nightshift_evals.dataset import LABELS
from nightshift_recorder.outcome import Outcome
from nightshift_telemetry.bundle import BundleError, open_bundle

ROOT = Path(__file__).resolve().parent.parent
REJECTED = "rejected"
SPLITS = ("dev", "validation", "pilot", "sample")
MAX_FILE_BYTES = 64 * 1024
RAW = "raw"
MAX_RAW_BYTES = 40_000_000


class DownloadError(Exception):
    """The download isn't what the workflow writes."""


@dataclass(frozen=True)
class Found:
    outcome: Outcome
    outcome_file: Path
    bundle: Path | None = None
    label: Path | None = None
    raw: Path | None = None


def download(run_id: str, folder: Path) -> None:
    if not run_id.isdecimal():
        raise DownloadError("RUN_ID must be the number of a workflow run")
    program = shutil.which("gh")
    if program is None:
        raise DownloadError("gh is not installed")
    command = [program, "run", "download", run_id, "--dir", str(folder)]
    if subprocess.run(command, check=False).returncode != 0:  # noqa: S603
        raise DownloadError("gh could not download the artifacts, see above")


def check_file(path: Path, most: int) -> None:
    if path.is_symlink() or not path.is_file():
        raise DownloadError(f"{path.name} is missing or not a regular file")
    if path.stat().st_size > most:
        raise DownloadError(f"{path.name} is too large")


def read(path: Path) -> bytes:
    check_file(path, MAX_FILE_BYTES)
    return path.read_bytes()


def matches(path: Path, expected: str | None) -> bytes:
    data = read(path)
    if hashlib.sha256(data).hexdigest() != expected:
        raise DownloadError(f"{path.name} doesn't have the hash in the outcome")
    return data


def check(folder: Path) -> list[Found]:
    """Check everything, and return it. Raises DownloadError at the first problem."""
    found = []
    bundles = {path.name: path for path in folder.glob("bundle-*/*")}
    labels = {path.name: path for path in folder.glob(f"label-*/{LABELS}/*")}
    for path in sorted(folder.glob("label-*/outcomes/*")):
        try:
            outcome = Outcome.model_validate_json(read(path))
        except ValidationError as error:
            raise DownloadError(f"{path.name} is not a valid outcome") from error
        if outcome.split not in SPLITS:
            raise DownloadError("an outcome names a split that isn't recorded")
        if outcome.incident_id is None:
            number = outcome.number
            raw = folder / f"raw-{number}" / f"{number}.zip"
            if raw.parent.exists():
                check_file(raw, MAX_RAW_BYTES)
                found.append(Found(outcome, path, raw=raw))
                continue
            found.append(Found(outcome, path))
            continue
        name = outcome.incident_id
        bundle = bundles.pop(name, None)
        label = labels.pop(f"{name}.json", None)
        if bundle is None or label is None:
            raise DownloadError(f"{name} lacks its bundle or its label")
        matches(bundle / "manifest.json", outcome.manifest_sha256)
        try:
            text = matches(label, outcome.label_sha256)
            if Label.model_validate_json(text).incident_id != name:
                raise DownloadError(f"the label of {name} belongs to another incident")
            # This checks the hash of every file against the manifest.
            with open_bundle(bundle):
                pass
        except (ValidationError, BundleError) as error:
            raise DownloadError(f"{name}: {error}") from error
        found.append(Found(outcome, path, bundle, label))
    if bundles or labels:
        raise DownloadError("there is a bundle or a label without an outcome")
    if not found:
        raise DownloadError("there are no outcomes in the download")
    return found


def store(found: list[Found], root: Path, run_id: str) -> None:
    """Move everything to its place. Nothing that is there already is replaced."""
    moves: list[tuple[Path, Path]] = []
    for item in found:
        if item.bundle is None or item.label is None:
            name = f"{run_id}-{item.outcome.number}.json"
            moves.append((item.outcome_file, root / REJECTED / name))
            if item.raw is not None:
                moves.append((item.raw, root / RAW / f"{run_id}-{item.raw.name}"))
            continue
        split = root / item.outcome.split
        moves.append((item.bundle, split / item.bundle.name))
        moves.append((item.label, split / LABELS / item.label.name))
    for _, target in moves:
        if target.exists():
            raise DownloadError(f"{target.name} is there already")
    for source, target in moves:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, target)


def get(run_id: str, root: Path, fetch: Callable[[str, Path], None] = download) -> str:
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".download-") as name:
        folder = Path(name)
        fetch(run_id, folder)
        found = check(folder)
        store(found, root, run_id)
    accepted = sum(item.outcome.accepted for item in found)
    repeat = "".join(
        f"\nRepeat: make lab-replay RAW={root.name}/{RAW}/{run_id}-{item.raw.name}"
        for item in found
        if item.raw is not None
    )
    return (
        f"{accepted} incidents are in {root.name}/, and every hash is right. "
        f"{len(found) - accepted} were rejected, see {root.name}/{REJECTED}/."
        f"{repeat}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="bundles_get.py")
    parser.add_argument("run_id")
    try:
        print(get(parser.parse_args().run_id, ROOT / "bundles"))
    except DownloadError as error:
        sys.exit(f"bundles-get: {error}. Nothing was stored.")


if __name__ == "__main__":
    main()
