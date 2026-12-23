"""Find the incidents of one split, with their labels.

    <root>/<split>/<incident_id>/            the bundle
    <root>/<split>/labels/<incident_id>.json the label

Only scoring code may import this module. tests/test_label_boundary.py checks that.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ValidationError

from nightshift_core.label import Label

LABELS = "labels"
MAX_LABEL_BYTES = 64 * 1024


class DatasetError(Exception):
    """The split is empty or doesn't fit together."""


class Split(StrEnum):
    DEV = "dev"
    VALIDATION = "validation"
    TEST = "test"


@dataclass(frozen=True)
class LabelledBundle:
    folder: Path
    label: Label


@dataclass(frozen=True)
class Dataset:
    split: Split
    items: tuple[LabelledBundle, ...]

    @property
    def labels(self) -> list[Label]:
        return [item.label for item in self.items]


def load_split(root: Path, split: Split) -> Dataset:
    folder = root / split.value
    names = sorted(p.name for p in folder.glob("*") if p.name != LABELS)
    labelled = sorted(path.name for path in (folder / LABELS).glob("*"))
    if not names:
        raise DatasetError(f"there are no incidents in {folder}")
    if labelled != [f"{name}.json" for name in names]:
        raise DatasetError("every bundle needs one label, and every label one bundle")
    items = [
        LabelledBundle(folder / name, _read_label(folder / LABELS / f"{name}.json"))
        for name in names
    ]
    return Dataset(split, tuple(items))


def canonical_sha256(items: Sequence[BaseModel]) -> str:
    """Hash the content of some models, so that spaces in a file don't matter."""
    data = [item.model_dump(mode="json", by_alias=True) for item in items]
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def labels_sha256(labels: Sequence[Label]) -> str:
    ordered = sorted(labels, key=lambda label: label.incident_id)
    return canonical_sha256(ordered)


def _read_label(path: Path) -> Label:
    if path.is_symlink() or path.stat().st_size > MAX_LABEL_BYTES:
        raise DatasetError(f"{path.name} is a link or too large")
    try:
        label = Label.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise DatasetError(f"{path.name} is not a valid label") from error
    if label.incident_id != path.stem:
        raise DatasetError(f"{path.name} belongs to another incident")
    return label
