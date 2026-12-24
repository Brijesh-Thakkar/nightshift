"""Prepare the incidents that visitors can choose (PRD section 11, "Incidents").

    make release-files RELEASE=bundles-1    copy the bundles for a GitHub release

apps/api/db/showcase.json lists them in order, with a difficulty that a person chose.
They come from the development split only: whoever publishes a test incident can never
use it for a fair test again. A label is read here to make the public answer, which goes
into the database. It never goes into the release.
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Self

from local_postgres import ROOT
from pydantic import Field, ValidationError, model_validator

from nightshift_api.views import Answer, Difficulty, TrueFault
from nightshift_core.label import Label
from nightshift_core.manifest import Manifest
from nightshift_core.model import IncidentId, StrictModel
from nightshift_evals.dataset import DatasetError, Split, load_split
from nightshift_evals.fault_catalogue import FAULTS
from nightshift_telemetry.bundle import MANIFEST, BundleError, open_bundle
from nightshift_worker.bundles import PINS, Pins, asset_name, pins_text

SHOWCASE = ROOT / "apps" / "api" / "db" / "showcase.json"
BUNDLES = ROOT / "bundles"
OUTPUT = ROOT / "dist"
SUMS = "SHA256SUMS"
# PRD section 5.2, in the words that a visitor sees after a run.
DESCRIPTIONS = {
    "F01": "CPU limit set too low",
    "F02": "Memory leak until out-of-memory restarts",
    "F03": "Redis memory limit too small, keys evicted",
    "F04": "Added latency between two services",
    "F05": "Connection resets between two services",
    "F06": "DNS lookups failing for one service",
    "F07": "Network policy blocks a needed path",
    "F08": "Wrong upstream address",
    "F09": "Invalid database credential after rotation",
    "F10": "Database connection pool too small",
    "F11": "Timeout shorter than normal response time",
    "F12": "Feature flag enables a broken path",
    "F13": "New version throws errors on one path",
    "F14": "New version runs one query per item",
    "F15": "Unlimited retries amplify a small failure",
    "F16": "Producer and consumer disagree on a message field",
    "F17": "Missing index after a migration",
    "F18": "Long transaction holds locks",
    "F19": "Poison message blocks the consumer",
    "F20": "Cache expiry causes a stampede on the database",
    "F21": "Readiness probe points at the wrong path",
    "F22": "Image tag doesn't exist",
    "F23": "Service targets the wrong port",
    "F24": "Payment provider slow or failing",
}


class ShowcaseError(Exception):
    """The incidents can't be published like this."""


class Choice(StrictModel):
    id: IncidentId
    difficulty: Difficulty


class Showcase(StrictModel):
    incidents: Annotated[tuple[Choice, ...], Field(max_length=12)]

    @model_validator(mode="after")
    def _each_only_once(self) -> Self:
        if len({choice.id for choice in self.incidents}) != len(self.incidents):
            raise ValueError("an incident is listed twice")
        return self


@dataclass(frozen=True)
class Item:
    id: str
    difficulty: str
    alert: str
    answer: str
    manifest_sha256: str
    folder: Path


def public_answer(label: Label) -> Answer:
    """What a visitor may see after a run. Severity, seed and decoys stay private."""
    return Answer(
        kind=label.kind.value,
        faults=tuple(
            TrueFault(
                component_id=fault.component_id,
                fault_type=FAULTS[fault.fault_id].family,
                description=DESCRIPTIONS[fault.fault_id],
                onset=fault.onset,
            )
            for fault in label.faults
        ),
        paths=label.paths,
        accepted_actions=label.accepted_actions,
    )


def load_showcase(
    chosen_file: Path = SHOWCASE, bundles: Path = BUNDLES
) -> tuple[Item, ...]:
    """Read and check every chosen incident. Nothing is written."""
    try:
        chosen = Showcase.model_validate_json(chosen_file.read_bytes()).incidents
    except ValidationError as error:
        raise ShowcaseError(f"{chosen_file.name} is not valid: {error}") from None
    if not chosen:
        raise ShowcaseError(f"no incident is chosen yet in {chosen_file.name}")
    try:
        found = {
            item.label.incident_id: item
            for item in load_split(bundles, Split.DEV).items
        }
        items = []
        for choice in chosen:
            if choice.id not in found:
                raise ShowcaseError(f"{choice.id} is not in the development split")
            folder = found[choice.id].folder
            with open_bundle(folder) as bundle:  # Checks every hash.
                alert = bundle.alert.model_dump_json()
            items.append(
                Item(
                    id=choice.id,
                    difficulty=choice.difficulty.value,
                    alert=alert,
                    answer=public_answer(found[choice.id].label).model_dump_json(),
                    manifest_sha256=_sha256(folder / MANIFEST),
                    folder=folder,
                )
            )
    except (DatasetError, BundleError) as error:
        raise ShowcaseError(str(error)) from None
    return tuple(items)


def write_release(
    release: str, items: tuple[Item, ...], output: Path = OUTPUT, pins: Path = PINS
) -> Path:
    """Copy exactly the files that each manifest names. Nothing is uploaded."""
    # Checked first, so that a wrong name leaves nothing behind.
    content = Pins(
        release=release, incidents={item.id: item.manifest_sha256 for item in items}
    )
    folder = output / release
    if folder.exists():
        raise ShowcaseError(
            f"{folder} exists. A release never changes, so use the next number, or "
            "delete the folder if it was never uploaded"
        )
    folder.mkdir(parents=True)
    for item in items:
        manifest = Manifest.model_validate_json((item.folder / MANIFEST).read_bytes())
        for name in (MANIFEST, *(name.value for name in manifest.files)):
            shutil.copyfile(item.folder / name, folder / asset_name(item.id, name))
    names = sorted(path.name for path in folder.iterdir())
    lines = [f"{_sha256(folder / name)}  {name}\n" for name in names]
    (folder / SUMS).write_text("".join(lines), encoding="utf-8")
    pins.write_text(pins_text(content), encoding="utf-8")
    return folder


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def release_name(text: str) -> str:
    if not re.fullmatch(r"bundles-[0-9]{1,4}", text):
        raise argparse.ArgumentTypeError("must look like bundles-1")
    return text


def main() -> None:
    parser = argparse.ArgumentParser(prog="showcase")
    parser.add_argument("release", type=release_name)
    release = parser.parse_args().release
    folder = write_release(release, load_showcase())
    files = [path for path in folder.iterdir()]
    size = sum(path.stat().st_size for path in files) / 1e6
    print(
        json.dumps({"files": len(files), "megabytes": round(size, 1)}),
        f"The files are in {folder.relative_to(ROOT)}. Nothing was uploaded.",
        "1. Look through them. Everybody will be able to download them.",
        f"2. On GitHub, make a release with the new tag {release}, and add every file.",
        "3. Commit apps/worker/src/nightshift_worker/bundles.json in a pull request.",
        "docs/runbooks/public-runs.md has the details.",
        sep="\n",
    )


if __name__ == "__main__":
    try:
        main()
    except ShowcaseError as error:
        print(f"showcase: {error}", file=sys.stderr)
        sys.exit(1)
