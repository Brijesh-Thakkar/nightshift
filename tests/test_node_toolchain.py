"""The Node tools come from the locked wheel and keep their files in the repository."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NPM = ROOT / "scripts" / "npm"
FOLDERS = (
    "npm_config_cache",
    "npm_config_userconfig",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "WRANGLER_LOG_PATH",
)
SWITCHES = {"WRANGLER_SEND_METRICS": "false", "CLOUDFLARE_CF_FETCH_ENABLED": "false"}


def make_environment() -> dict[str, str]:
    """Ask make for the variables it exports."""
    make, env = shutil.which("make"), shutil.which("env")
    assert make is not None
    assert env is not None
    result = subprocess.run(  # noqa: S603  (fixed command, no shell)
        [make, "--silent", "--eval", f"show-env:\n\t@{env} -0", "show-env"],
        cwd=ROOT, capture_output=True, text=True, check=True,
        # Start without them, so a value from the caller can't hide a missing one.
        env={"PATH": os.environ["PATH"]},
    )  # fmt: skip
    return dict(line.split("=", 1) for line in result.stdout.split("\0") if line)


def npm(*arguments: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  (our own wrapper, no shell)
        [str(NPM), *arguments],
        cwd=ROOT, capture_output=True, text=True, check=False, env=env,
    )  # fmt: skip


def test_make_keeps_tool_files_in_the_repository() -> None:
    exported = make_environment()
    for name in FOLDERS:
        assert Path(exported[name]).is_relative_to(ROOT / ".cache"), name
    for name, value in SWITCHES.items():
        assert exported[name] == value


def test_npm_uses_the_locked_node() -> None:
    result = npm("version", "--json", env=make_environment())
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["node"] == "24.19.0"


@pytest.mark.parametrize("name", FOLDERS)
def test_npm_refuses_to_run_without_the_folders(name: str) -> None:
    environment = make_environment()
    del environment[name]
    result = npm("version", env=environment)
    assert result.returncode == 1
    assert name in result.stderr


def test_npm_settings() -> None:
    settings = (ROOT / ".npmrc").read_text(encoding="utf-8").splitlines()
    assert {
        "min-release-age=7",
        "ignore-scripts=true",
        "save-exact=true",
        "engine-strict=true",
    } <= set(settings)


def test_versions_are_exact_and_the_lock_has_hashes() -> None:
    for folder in ("", "apps/web", "apps/edge"):
        manifest = json.loads((ROOT / folder / "package.json").read_text("utf-8"))
        assert manifest["private"] is True
        for kind in ("dependencies", "devDependencies"):
            for name, version in manifest.get(kind, {}).items():
                assert re.fullmatch(r"\d+\.\d+\.\d+", version), name
    lock = json.loads((ROOT / "package-lock.json").read_text("utf-8"))
    for path, package in lock["packages"].items():
        # A bundled package ships inside its parent, and the parent's hash covers it.
        if package.get("link") or package.get("inBundle"):
            continue
        if path.startswith("node_modules/"):
            assert package["resolved"].startswith("https://registry.npmjs.org/"), path
            assert package["integrity"].startswith("sha512-"), path


# Cloudflare builds the Worker from GitHub with only Node and npm. What follows checks
# the settings its build reads. Whether it really builds needs an account.
MANIFEST = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
SCRIPT = "build:cloudflare"


def worker_settings() -> dict[str, object]:
    text = (ROOT / "apps" / "edge" / "wrangler.jsonc").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("//")]
    settings: dict[str, object] = json.loads(
        re.sub(r",(\s*[}\]])", r"\1", "\n".join(lines))
    )
    return settings


def test_cloudflare_uses_our_versions() -> None:
    node = (ROOT / ".node-version").read_text(encoding="utf-8").strip()
    versions = json.loads(npm("version", "--json", env=make_environment()).stdout)
    assert node == versions["node"] == MANIFEST["engines"]["node"]
    assert MANIFEST["packageManager"] == f"npm@{versions['npm']}"


def test_the_build_needs_only_node(tmp_path: Path) -> None:
    command = MANIFEST["scripts"][SCRIPT]
    assert not re.search(r"\b(npm|npx|uv|python\d*|make|wrangler)\b", command)
    # Leave out every local tool folder. scripts/npm adds only the one with Node.
    environment = {**make_environment(), "PATH": "/usr/bin:/bin"}
    result = subprocess.run(  # noqa: S603
        [str(NPM), "run", SCRIPT, "--", f"--outDir={tmp_path / 'site'}"],
        cwd=ROOT, env=environment, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "site" / "index.html").is_file()
    assert os.listdir(tmp_path / "site" / "assets")


def test_the_worker_serves_what_the_build_writes() -> None:
    command = MANIFEST["scripts"][SCRIPT]
    assert "vite build apps/web" in command
    assert "--outDir" not in command
    assets = worker_settings()["assets"]
    assert isinstance(assets, dict)
    served = ROOT / "apps" / "edge" / assets["directory"]
    assert served.resolve() == ROOT / "apps" / "web" / "dist"


def test_the_worker_has_the_name_it_has_in_cloudflare() -> None:
    """With another name, the build fails or makes a second Worker without the key."""
    assert worker_settings()["name"] == "nightshift"


def test_the_site_has_one_public_address() -> None:
    settings = worker_settings()
    assert settings["workers_dev"] is True
    assert settings["preview_urls"] is False


def test_the_worker_calls_the_production_api() -> None:
    """Google's fixed address for the service `api`, as an origin without a path."""
    variables = worker_settings()["vars"]
    assert isinstance(variables, dict)
    assert re.fullmatch(
        r"https://api-[0-9]+\.us-east1\.run\.app", variables["API_ORIGIN"]
    )
