"""Checks on the shop's image (SEC-21). Docker isn't needed here.

The Dockerfile's own copy and install commands run in a temporary folder. The lab
workflow builds the real image and starts it with a read-only filesystem.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHOP = ROOT / "lab" / "services"
DOCKERFILE = SHOP / "Dockerfile"


def instructions(path: Path = DOCKERFILE) -> list[tuple[str, str]]:
    """Return each instruction and its arguments, with continued lines joined."""
    lines = path.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    pairs = [line.split(None, 1) for line in code.replace("\\\n", " ").splitlines()]
    return [(pair[0], " ".join(pair[1].split())) for pair in pairs if pair]


def stage(name: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    inside = False
    for instruction, arguments in instructions():
        if instruction == "FROM":
            inside = arguments.endswith(f" AS {name}")
        elif inside:
            found.append((instruction, arguments))
    assert found, f"no stage named {name}"
    return found


def base_images(path: Path) -> set[str]:
    return {
        arguments.rpartition(" AS ")[0]
        for name, arguments in instructions(path)
        if name == "FROM"
    }


def test_it_starts_from_the_same_pinned_images_as_the_api() -> None:
    """The runner then downloads one Python image, and one update covers both."""
    images = base_images(DOCKERFILE)
    assert images == base_images(ROOT / "apps" / "api" / "Dockerfile")
    assert all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images)


def test_the_runtime_has_no_root_user_and_no_build_tools() -> None:
    runtime = stage("runtime")
    [user] = [value for name, value in runtime if name == "USER"]
    assert re.fullmatch(r"[1-9]\d{3,}:[1-9]\d{3,}", user)
    commands = " ".join(value for name, value in runtime if name == "RUN")
    for path in ("/usr/local/bin/pip*", "site-packages/pip", "ensurepip"):
        assert path in commands
    copies = [value for name, value in runtime if name == "COPY"]
    assert copies == ["--from=build /app/.venv /app/.venv"]


def test_the_build_sees_only_the_shop() -> None:
    lines = DOCKERFILE.with_name("Dockerfile.dockerignore").read_text().splitlines()
    assert [line for line in lines if line and not line.startswith("#")] == [
        "*",
        "!pyproject.toml",
        "!uv.lock",
        "!lab/services/pyproject.toml",
        "!lab/services/src",
        "**/__pycache__",
    ]


@pytest.fixture(scope="module")
def environment(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the build stage's COPY and `uv sync` lines, and return the new .venv."""
    source = tmp_path_factory.mktemp("image")
    target = source / "out"
    settings = {
        **{key: value for key, value in os.environ.items() if key[:3] != "UV_"},
        "UV_PROJECT_ENVIRONMENT": str(target),
        "UV_PYTHON": sys.executable,
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_CACHE_DIR": str(ROOT / ".cache" / "uv"),
        "UV_OFFLINE": "1",  # `make setup` already downloaded every package.
    }
    settings.pop("VIRTUAL_ENV", None)
    for name, arguments in stage("build"):
        if name == "COPY" and not arguments.startswith("--from"):
            *paths, destination = arguments.split()
            for path in paths:
                copy(ROOT / path, source / destination, destination.endswith("/"))
        elif name == "RUN":
            command = shlex.split(arguments)
            assert command[0] == "uv"
            result = subprocess.run(  # noqa: S603
                [str(ROOT / ".tools" / "bin" / "uv"), *command[1:]],
                cwd=source,
                env=settings,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
    return target


def copy(path: Path, destination: Path, into: bool) -> None:
    if path.is_dir():
        shutil.copytree(path, destination)
        return
    target = destination / path.name if into else destination
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, target)


def test_only_the_shop_is_installed(environment: Path) -> None:
    packages = environment / "lib" / "python3.15" / "site-packages"
    names = {
        item.metadata["Name"].lower() for item in distributions(path=[str(packages)])
    }
    ours = {name for name in names if name.startswith("nightshift")}
    assert ours == {"nightshift-shop"}
    for name in ("pytest", "fakeredis", "pixeltable-pgserver", "duckdb", "pip", "uv"):
        assert name not in names
    # The migrations are data files, so they are easy to lose.
    assert list((packages / "nightshift_shop" / "migrations").glob("*.sql"))


def test_the_image_starts_every_service_by_name(environment: Path) -> None:
    [entry] = [value for name, value in stage("runtime") if name == "ENTRYPOINT"]
    program, *arguments = json.loads(entry)
    assert program == "/app/.venv/bin/python"
    result = subprocess.run(  # noqa: S603
        [str(environment / "bin" / "python"), *arguments, "--help"],
        cwd="/",
        env={},
        capture_output=True,
        text=True,
        check=True,
    )
    for name in ("gateway", "payment-provider", "migrate", "seed"):
        assert name in result.stdout
