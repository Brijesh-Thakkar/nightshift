"""The patched versions of the shop apply, run and look like any other version."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from export_log_templates import SOURCE, collect
from shop_words import revealing_words

from nightshift_core.components import ComponentId
from nightshift_faults.releases import PATCHES, PatchError

AMOUNT = 20


def patched(name: str, folder: Path) -> Path:
    package = folder / SOURCE.name
    shutil.copytree(SOURCE, package, ignore=shutil.ignore_patterns("__pycache__"))
    PATCHES[name].apply(package, AMOUNT)
    return package


@pytest.mark.parametrize("name", PATCHES)
def test_a_patched_service_can_be_loaded(name: str, tmp_path: Path) -> None:
    package = patched(name, tmp_path)
    service = PATCHES[name].service or ComponentId.CATALOG
    module = f"nightshift_shop.services.{service.value.replace('-', '_')}"
    code = f"import {module} as m; print(m.__file__)"
    result = subprocess.run(  # noqa: S603  (this Python, no shell)
        [sys.executable, "-c", code],
        env={"PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.startswith(str(package))


@pytest.mark.parametrize("name", PATCHES)
def test_a_patch_changes_the_code_but_no_log_message(name: str, tmp_path: Path) -> None:
    """The sanitizer knows the normal messages, so a new one would stand out."""
    package = patched(name, tmp_path)
    assert collect(package) == collect(SOURCE)
    changed = [
        path
        for path in SOURCE.rglob("*.py")
        if path.read_bytes() != (package / path.relative_to(SOURCE)).read_bytes()
    ]
    assert changed


@pytest.mark.parametrize("name", PATCHES)
def test_a_patch_holds_no_revealing_word(name: str, tmp_path: Path) -> None:
    for path in patched(name, tmp_path).rglob("*.py"):
        assert not revealing_words(path.read_text(encoding="utf-8")), path.name


def test_a_patch_for_another_version_is_refused(tmp_path: Path) -> None:
    package = patched("queue-mark", tmp_path)
    with pytest.raises(PatchError, match="payment.py"):
        PATCHES["queue-mark"].apply(package, AMOUNT)
