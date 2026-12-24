"""Checks on check_image.sh and scan_image.sh, with fake docker, curl and Trivy.

These prove how the scripts decide. Only CI, which has Docker, proves the image.
"""

import os
import subprocess
from pathlib import Path

import pytest
from fake_programs import FakePrograms, Rule

ROOT = Path(__file__).resolve().parent.parent
IMAGE, COMMIT = "api:test", "abcdef0123"
COMMIT_LINE = f"NIGHTSHIFT_GIT_COMMIT={COMMIT}\n"


def docker_rules(**changes: Rule) -> list[Rule]:
    """Return the answers of a good image, with some of them replaced."""
    rules = {
        "user": Rule(r"^image inspect .*Config\.User", "10001:10001\n"),
        "commit": Rule(r"^image inspect .*Config\.Env", COMMIT_LINE),
        "run": Rule(r"^run ", "container-1\n"),
        "port": Rule(r"^port ", "127.0.0.1:49153\n"),
        "uid": Rule(r"^exec container-1 id -u", "10001\n"),
        "ca": Rule(r"^exec container-1 sh -c .*SSL_CERT_FILE"),
        "tools": Rule(r"^exec container-1 sh -c .*command -v"),
        "save": Rule(r"^save ", "small image"),
        "logs": Rule(r"^logs ", "log line\n"),
        "rm": Rule(r"^rm "),
    }  # fmt: skip
    assert set(changes) <= set(rules)
    return list({**rules, **changes}.values())


def curl_rules(**changes: Rule) -> list[Rule]:
    rules = {
        "healthz": Rule(r"http://127\.0\.0\.1:49153/healthz$", "200"),
        "health": Rule(r"http://127\.0\.0\.1:49153/health$", "200"),
        "status": Rule(r"http://127\.0\.0\.1:49153/api/v1/status$", "401"),
    }
    assert set(changes) <= set(rules)
    return list({**rules, **changes}.values())


def run(
    script: str, fakes: FakePrograms, *arguments: str, **settings: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [str(ROOT / "scripts" / script), *arguments],
        env={
            "PATH": f"{fakes.folder}:{os.environ['PATH']}",
            "HOME": str(fakes.folder),
            "CHECK_IMAGE_TRIES": "3",
            "CHECK_IMAGE_WAIT_S": "0",
            **settings,
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def fakes(tmp_path: Path) -> FakePrograms:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add("docker", *docker_rules())
    fakes.add("curl", *curl_rules())
    return fakes


def test_a_good_image_passes(fakes: FakePrograms) -> None:
    result = run("check_image.sh", fakes, "api", IMAGE, COMMIT)
    assert result.returncode == 0, result.stderr
    command = next(call for call in fakes.calls("docker") if call[1] == "run")
    for option in (
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--publish=127.0.0.1::8080",
    ):
        assert option in command
    assert "--privileged" not in command
    assert fakes.calls("docker")[-1] == ["docker", "rm", "--force", "container-1"]


def test_the_worker_refuses_a_call_without_a_token(fakes: FakePrograms) -> None:
    task = r"--request POST http://127\.0\.0\.1:49153/internal/tasks/run$"
    for status, code in (("401", 0), ("200", 1), ("500", 1)):
        fakes.add("curl", Rule("/health$", "200"), Rule(task, status))
        result = run("check_image.sh", fakes, "worker", IMAGE, COMMIT)
        assert result.returncode == code, result.stderr
    command = next(call for call in fakes.calls("docker") if call[1] == "run")
    assert "--env=NIGHTSHIFT_WORKER_ENVIRONMENT=production" in command
    assert not any("KEY" in option for option in command)


def test_waits_until_the_server_answers(fakes: FakePrograms) -> None:
    fakes.add("curl", Rule("/health$", "000", code=7, times=2), *curl_rules())
    assert run("check_image.sh", fakes, "api", IMAGE, COMMIT).returncode == 0


BAD_DOCKER = {
    "root by name": {"user": Rule("Config.User", "root\n")},
    "root by number": {"user": Rule("Config.User", "0:0\n")},
    "no user": {"user": Rule("Config.User", "\n")},
    "root while running": {"uid": Rule("id -u", "0\n")},
    "another commit": {"commit": Rule("Config.Env", "NIGHTSHIFT_GIT_COMMIT=1234567\n")},
    "does not start": {"run": Rule("^run ", code=125)},
    "no CA file": {"ca": Rule("SSL_CERT_FILE", code=1)},
    "pip or uv is there": {"tools": Rule("command -v", code=1)},
    "save fails": {"save": Rule("^save ", code=1)},
}


@pytest.mark.parametrize("name", BAD_DOCKER)
def test_a_bad_image_fails(fakes: FakePrograms, name: str) -> None:
    fakes.add("docker", *docker_rules(**BAD_DOCKER[name]))
    result = run("check_image.sh", fakes, "api", IMAGE, COMMIT)
    assert result.returncode != 0
    assert "unexpected call" not in result.stderr


@pytest.mark.parametrize(
    "changes",
    [
        {"healthz": Rule("/healthz$", "500")},
        {"healthz": Rule("/healthz$", "000", code=7)},
        {"health": Rule("/health$", "404")},
        {"status": Rule("/status$", "200")},
        {"status": Rule("/status$", "500")},
    ],
)
def test_wrong_answers_fail(fakes: FakePrograms, changes: dict[str, Rule]) -> None:
    fakes.add("curl", *curl_rules(**changes))
    result = run("check_image.sh", fakes, "api", IMAGE, COMMIT)
    assert result.returncode != 0
    # The container is removed after a failure too, and its log is shown.
    assert "log line" in result.stderr
    assert fakes.calls("docker")[-1][1] == "rm"


def test_a_large_image_fails(fakes: FakePrograms) -> None:
    result = run(
        "check_image.sh", fakes, "api", IMAGE, COMMIT, CHECK_IMAGE_MAX_BYTES="5"
    )
    assert result.returncode != 0
    assert "larger than" in result.stderr


def test_the_size_limit_is_200_mb() -> None:
    text = (ROOT / "scripts" / "check_image.sh").read_text(encoding="utf-8")
    assert "CHECK_IMAGE_MAX_BYTES:-200000000}" in text


@pytest.mark.parametrize(
    "arguments",
    [[], [IMAGE, COMMIT], ["api", IMAGE, "not-hex"], ["edge", IMAGE, COMMIT]],
)
def test_bad_arguments_are_refused(fakes: FakePrograms, arguments: list[str]) -> None:
    assert run("check_image.sh", fakes, *arguments).returncode != 0
    assert fakes.calls() == []


@pytest.mark.parametrize("code", [0, 1])
def test_the_scan_result_decides(tmp_path: Path, code: int) -> None:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add(
        "trivy", Rule("^--version", "Version: 0.77.0\n"), Rule("^image ", code=code)
    )
    result = run("scan_image.sh", fakes, IMAGE, TRIVY_DIR=str(fakes.folder))
    assert (result.returncode == 0) == (code == 0)
    command = fakes.calls("trivy")[-1]
    for option in ("--severity=HIGH,CRITICAL", "--ignore-unfixed", "--exit-code=1"):
        assert option in command
    assert command[-1] == IMAGE


def test_a_wrong_trivy_download_is_not_run(tmp_path: Path) -> None:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add("curl", Rule("trivy_0.77.0_Linux-64bit.tar.gz$"))
    empty = tmp_path / "empty"
    empty.mkdir()
    result = run("scan_image.sh", fakes, IMAGE, TRIVY_DIR=str(empty))
    assert result.returncode != 0
    assert "SHA-256" in result.stderr
    assert list(empty.iterdir()) == []
