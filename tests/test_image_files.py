"""Checks on the container files, and on the environment that they build (SEC-21).

Docker isn't needed here: the Dockerfile's own copy and install commands run in a
temporary folder. CI builds the real image and runs scripts/check_image.sh on it.
"""

import http.client
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import distributions
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "abcdef0123"
DATABASE = (
    "postgresql://fake:fake@db.example.invalid/fake"
    "?sslmode=verify-full&sslrootcert=system"
)
# What each service gets in production, with fake values. The worker has no LLM key
# here: it must start without one, and only a run needs it.
SETTINGS = {
    "api": {
        "NIGHTSHIFT_API_ENVIRONMENT": "production",
        "NIGHTSHIFT_API_DATABASE_URL": DATABASE,
        "NIGHTSHIFT_API_EDGE_HMAC_KEY": "ab" * 32,
    },
    "worker": {
        "NIGHTSHIFT_WORKER_ENVIRONMENT": "production",
        "NIGHTSHIFT_WORKER_DATABASE_URL": DATABASE,
        "NIGHTSHIFT_WORKER_TASK_AUDIENCE": "https://worker.example.invalid",
        "NIGHTSHIFT_WORKER_TASK_ACCOUNT": "tasks-invoker@fake.example.invalid",
    },
}
# The API never gets the agent, and the worker never gets the labels or the scoring.
OURS = {
    "api": {"nightshift-api", "nightshift-core", "nightshift-runs"},
    "worker": {
        "nightshift-agent",
        "nightshift-core",
        "nightshift-runs",
        "nightshift-telemetry",
        "nightshift-worker",
    },
}


def instructions(service: str) -> list[tuple[str, str]]:
    """Return each instruction and its arguments, with continued lines joined."""
    dockerfile = ROOT / "apps" / service / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    joined = "\n".join(lines).replace("\\\n", " ")
    pairs = [line.split(None, 1) for line in joined.splitlines() if line.strip()]
    return [(name, " ".join(rest.split())) for name, rest in pairs]


def stage(service: str, name: str) -> list[tuple[str, str]]:
    """Return the instructions of one build stage."""
    found: list[tuple[str, str]] = []
    inside = False
    for instruction, arguments in instructions(service):
        if instruction == "FROM":
            inside = arguments.endswith(f" AS {name}")
        elif inside:
            found.append((instruction, arguments))
    assert found, f"no stage named {name}"
    return found


def variables(service: str, name: str) -> dict[str, str]:
    return dict(
        pair.split("=", 1)
        for instruction, arguments in stage(service, name)
        if instruction == "ENV"
        for pair in shlex.split(arguments)
    )


def test_base_images_are_pinned_by_digest(service: str) -> None:
    images = [arguments for name, arguments in instructions(service) if name == "FROM"]
    pinned = re.compile(r"(\S+):(\S+)@sha256:[0-9a-f]{64} AS \w+")
    matches = [pinned.fullmatch(image) for image in images]
    assert all(matches), images
    found = {(match[1], match[2]) for match in matches if match}
    python = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert found == {
        ("ghcr.io/astral-sh/uv", "0.14.0"),
        ("python", f"{python}-slim"),
    }
    # Both Python stages must use one digest, or the copied environment could break.
    assert len({image.rpartition(" AS ")[0] for image in images}) == 2


def test_runs_as_a_numeric_user_that_is_not_root(service: str) -> None:
    users = [
        arguments for name, arguments in stage(service, "runtime") if name == "USER"
    ]
    assert len(users) == 1
    assert re.fullmatch(r"[1-9]\d{3,}:[1-9]\d{3,}", users[0])


def test_the_ca_file_is_set_for_psycopg(service: str) -> None:
    """Without it, test_database_tls.py shows that no server is accepted."""
    value = variables(service, "runtime").get("SSL_CERT_FILE")
    assert value == "/etc/ssl/certs/ca-certificates.crt"


def test_no_secret_goes_into_the_image(service: str) -> None:
    arguments = [value for name, value in instructions(service) if name == "ARG"]
    assert arguments == ["GIT_COMMIT"]
    names = set(variables(service, "runtime"))
    assert not {
        name for name in names if name.startswith(f"NIGHTSHIFT_{service.upper()}_")
    }
    assert "NIGHTSHIFT_GIT_COMMIT" in names


def test_pip_is_removed_from_the_runtime(service: str) -> None:
    commands = " ".join(
        value for name, value in stage(service, "runtime") if name == "RUN"
    )
    for path in ("/usr/local/bin/pip*", "site-packages/pip", "ensurepip"):
        assert path in commands
    copies = [value for name, value in stage(service, "runtime") if name == "COPY"]
    assert copies == ["--from=build /app/.venv /app/.venv"]


def test_only_the_needed_files_reach_the_build() -> None:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [line for line in lines if line and not line.startswith("#")]
    assert rules == [
        "*",
        "!pyproject.toml",
        "!uv.lock",
        "!apps/api/pyproject.toml",
        "!apps/api/src",
        "!apps/worker/pyproject.toml",
        "!apps/worker/src",
        "!packages/agent/pyproject.toml",
        "!packages/agent/src",
        "!packages/core/pyproject.toml",
        "!packages/core/src",
        "!packages/runs/pyproject.toml",
        "!packages/runs/src",
        "!packages/telemetry/pyproject.toml",
        "!packages/telemetry/src",
        "**/__pycache__",
    ]


@pytest.fixture(scope="module", params=["api", "worker"])
def service(request: pytest.FixtureRequest) -> str:
    name: str = request.param
    return name


@pytest.fixture(scope="module")
def environment(service: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the build stage's COPY and `uv sync` lines, and return the new .venv."""
    source = tmp_path_factory.mktemp("image")
    target = source / "out"
    settings = {
        **{key: value for key, value in os.environ.items() if key[:3] != "UV_"},
        **variables(service, "build"),
        "UV_PROJECT_ENVIRONMENT": str(target),
        "UV_PYTHON": sys.executable,
        "UV_CACHE_DIR": str(ROOT / ".cache" / "uv"),
        "UV_OFFLINE": "1",  # `make setup` already downloaded every package.
    }
    settings.pop("UV_NO_CACHE", None)
    settings.pop("VIRTUAL_ENV", None)
    for name, arguments in stage(service, "build"):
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


def test_every_package_is_installed_by_hash(service: str) -> None:
    commands = [value for name, value in stage(service, "build") if name == "RUN"]
    assert len(commands) == 2
    for command in commands:
        for option in ("--frozen", "--no-dev", f"--package nightshift-{service}"):
            assert option in command
        assert "--no-verify-hashes" not in command
    # --frozen doesn't compare the lock with the manifests. `make setup` does.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "$(UV) sync --locked" in makefile


def test_only_the_needed_packages_are_installed(
    service: str, environment: Path
) -> None:
    packages = environment / "lib" / "python3.15" / "site-packages"
    names = {
        item.metadata["Name"].lower() for item in distributions(path=[str(packages)])
    }
    ours = {name for name in names if name.startswith("nightshift")}
    assert ours == OURS[service]
    for name in ("pytest", "ruff", "mypy", "pixeltable-pgserver", "pip", "uv"):
        assert name not in names
    # An editable install would point at source files that the image doesn't have.
    assert (packages / f"nightshift_{service}" / "app.py").is_file()
    assert list((packages / f"nightshift_{service}" / "__pycache__").glob("app.*.pyc"))


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port: int = listener.getsockname()[1]
        return port


def command(service: str) -> list[str]:
    commands = [value for name, value in stage(service, "runtime") if name == "CMD"]
    assert len(commands) == 1
    parts: list[str] = json.loads(commands[0])
    return parts


@contextmanager
def server(
    service: str, environment: Path, log: Path, **changes: str
) -> Iterator[subprocess.Popen[bytes]]:
    """Run the image's own command in the environment that it would have."""
    program, *arguments = command(service)
    assert program == "/app/.venv/bin/python"
    settings = {
        **variables(service, "runtime"),
        "NIGHTSHIFT_GIT_COMMIT": COMMIT,
        **SETTINGS[service],
        # uvicorn would start more processes, or trust any proxy, because of these.
        "WEB_CONCURRENCY": "3",
        "FORWARDED_ALLOW_IPS": "*",
        **changes,
    }
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603
            [str(environment / "bin" / "python"), *arguments],
            cwd="/",
            env=settings,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        yield process
    finally:
        process.kill()
        process.wait()


def request(port: int, path: str, method: str = "GET") -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, path)
    return connection.getresponse()


def test_the_server_runs_as_it_will_in_the_image(
    service: str, environment: Path, tmp_path: Path
) -> None:
    port, log = free_port(), tmp_path / "log"
    with server(service, environment, log, PORT=str(port)) as process:
        deadline = time.monotonic() + 30
        while True:
            try:
                response = request(port, "/health")
                break
            except ConnectionRefusedError:
                assert process.poll() is None, log.read_text()
                assert time.monotonic() < deadline
                time.sleep(0.05)
        assert response.status == 200
        assert response.getheader("Server") is None
        if service == "api":
            assert request(port, "/healthz").status == 200
            assert request(port, "/api/v1/status").status == 401
        else:
            assert request(port, "/internal/tasks/run", "POST").status == 401

        # 00000000 is 0.0.0.0, which Cloud Run needs.
        listening = Path("/proc/net/tcp").read_text()
        assert f" 00000000:{port:04X} 00000000:0000 0A " in listening
        children = Path(f"/proc/{process.pid}/task/{process.pid}/children")
        assert children.read_text() == ""

        process.send_signal(signal.SIGTERM)
        assert process.wait(10) in (0, -signal.SIGTERM)
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    # Every line is from our own logger.
    assert {line["logger"] for line in lines} == {f"nightshift_{service}"}
    events = [line["event"] for line in lines]
    if service == "api":
        assert events.count("request") == 3
    else:
        assert events.count("task refused") == 1


@pytest.mark.parametrize("port", ["", "abc", "0", "65536", "-1"])
def test_refuses_a_bad_port(
    service: str, environment: Path, tmp_path: Path, port: str
) -> None:
    log = tmp_path / "log"
    with server(service, environment, log, PORT=port) as process:
        assert process.wait(20) != 0
    assert "PORT must be a number from 1 to 65535" in log.read_text()
