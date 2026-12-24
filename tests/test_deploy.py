"""Checks on the deploy script, with fake docker, gcloud and curl (SEC-08, SEC-26).

They prove the order, the stops and the rollback. They can't prove that Google Cloud
accepts these commands. That needs a real account.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import deploy
import pytest
from fake_programs import FakePrograms, Rule

COMMIT = "0123456789abcdef0123456789abcdef01234567"
POOL = "projects/123456789012/locations/global/workloadIdentityPools/github"
PROVIDER = f"{POOL}/providers/github"
REPOSITORY = "us-east1-docker.pkg.dev/example-project/nightshift/api"
DIGEST = f"{REPOSITORY}@sha256:{'ab' * 32}"
TAGGED = "https://candidate---api-abc123-ue.a.run.app"
SITE = "https://site.example.test"
HEAD = deploy.newest_migration()
OLD, NEW = "api-00001-old", "api-00002-new"
ID_TOKEN, ACCESS_TOKEN = "github-token-marker", "google-token-marker"  # noqa: S105
WORKER_REPOSITORY = "us-east1-docker.pkg.dev/example-project/nightshift/worker"
WORKER_DIGEST = f"{WORKER_REPOSITORY}@sha256:{'cd' * 32}"
WORKER_OLD, WORKER_NEW = "worker-00001-old", "worker-00002-new"
WORKER_SHIFT = f"--to-revisions={WORKER_NEW}=100"
WORKER_RESTORE = f"--to-revisions={WORKER_OLD}=100"
SHIFT = f"--to-revisions={NEW}=100"
RESTORE = f"--to-revisions={OLD}=100"


def service(*traffic: dict[str, object], image: str = DIGEST) -> str:
    return json.dumps(
        {
            "spec": {"template": {"spec": {"containers": [{"image": image}]}}},
            "status": {"traffic": list(traffic)},
        }
    )


BEFORE = service({"revisionName": OLD, "percent": 100, "latestRevision": True})
AFTER = service(
    {"revisionName": OLD, "percent": 100},
    {"revisionName": NEW, "tag": "candidate", "url": TAGGED},
)


WORKER_BEFORE = service({"revisionName": WORKER_OLD, "percent": 100})
WORKER_AFTER = service(
    {"revisionName": WORKER_OLD, "percent": 100},
    {
        "revisionName": WORKER_NEW,
        "tag": "candidate",
        "url": "https://candidate---worker-abc123-ue.a.run.app",
    },
    image=WORKER_DIGEST,
)


def answer(status: int, body: object) -> str:
    return f"{json.dumps(body)}\n{status}"


def site(commit: str = COMMIT, database: str = "ok", revision: object = HEAD) -> str:
    return answer(
        200,
        {
            "service": "nightshift-api",
            "version": "0.0.0",
            "commit": commit,
            "database": database,
            "schema_revision": revision,
        },
    )


def gcloud(**changes: Rule) -> list[Rule]:
    rules = {
        "config": Rule("^iam workload-identity-pools create-cred-config "),
        "login": Rule("^auth login "),
        "token": Rule("^auth print-access-token", f"{ACCESS_TOKEN}\n"),
        "worker before": Rule("^run services describe worker ", WORKER_BEFORE, times=1),
        "worker deploy": Rule("^run deploy worker "),
        "worker after": Rule("^run services describe worker ", WORKER_AFTER),
        "worker shift": Rule(f"^run services update-traffic worker .*{WORKER_SHIFT}"),
        "worker restore": Rule(
            f"^run services update-traffic worker .*{WORKER_RESTORE}"
        ),
        "before": Rule("^run services describe api ", BEFORE, times=1),
        "deploy": Rule("^run deploy api "),
        "after": Rule("^run services describe api ", AFTER),
        "shift": Rule(f"^run services update-traffic api .*{SHIFT}"),
        "restore": Rule(f"^run services update-traffic api .*{RESTORE}"),
    }
    assert set(changes) <= set(rules)
    return list({**rules, **changes}.values())


def docker(**changes: Rule) -> list[Rule]:
    rules = {
        "build": Rule("^build "),
        "login": Rule("^login ", reads_input=True),
        "push": Rule("^push "),
        "worker digest": Rule(
            f"^image inspect .*{WORKER_REPOSITORY}:", f"{WORKER_DIGEST}\n"
        ),
        "digest": Rule("^image inspect ", f"other@sha256:{'00' * 32}\n{DIGEST}\n"),
    }
    assert set(changes) <= set(rules)
    return list({**rules, **changes}.values())


def curl(**changes: Rule) -> list[Rule]:
    rules = {
        "live": Rule(f"{SITE}/api/v1/status$", site(commit="abcdef0"), times=1),
        "health": Rule(f"{TAGGED}/health$", answer(200, {"status": "ok"})),
        "unsigned": Rule(f"{TAGGED}/api/v1/status$", answer(401, {})),
        "public": Rule(f"{SITE}/api/v1/status$", site()),
    }
    assert set(changes) <= set(rules)
    return list({**rules, **changes}.values())


@pytest.fixture
def fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakePrograms:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add("docker", *docker())
    fakes.add("gcloud", *gcloud())
    fakes.add("curl", *curl())
    fakes.add("check_image.sh", Rule(""))
    fakes.add("scan_image.sh", Rule(""))
    temporary = tmp_path / "runner"
    temporary.mkdir()
    for name, value in {
        "PATH": f"{fakes.folder}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(temporary),
        "GITHUB_SHA": COMMIT,
        "GCP_PROJECT_ID": "example-project",
        "GCP_SIGN_IN_PROVIDER": PROVIDER,
        "PUBLIC_URL": SITE,
        "WORKER_ENABLED": "true",
        "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.example.test/id?api-version=2",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": ID_TOKEN,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(deploy, "SCRIPTS", fakes.folder)
    monkeypatch.setattr(deploy, "WAIT_S", 0.0)
    return fakes


def texts(fakes: FakePrograms) -> list[str]:
    return [" ".join(call) for call in fakes.calls()]


def position(fakes: FakePrograms, part: str) -> int:
    found = [number for number, text in enumerate(texts(fakes)) if part in text]
    assert found, f"never called: {part}"
    return found[0]


def called(fakes: FakePrograms, part: str) -> bool:
    return any(part in text for text in texts(fakes))


def assert_signed_out(fakes: FakePrograms) -> None:
    assert list(Path(os.environ["RUNNER_TEMP"]).iterdir()) == []


def fails(fakes: FakePrograms, message: str) -> None:
    with pytest.raises(deploy.DeployError, match=message):
        deploy.main()
    assert_signed_out(fakes)


def test_a_good_deploy_runs_in_order(
    fakes: FakePrograms, capfd: pytest.CaptureFixture[str]
) -> None:
    deploy.main()
    order = [
        f"curl .*{SITE}",
        f"check_image.sh worker {WORKER_REPOSITORY}:{COMMIT} {COMMIT}",
        f"scan_image.sh {WORKER_REPOSITORY}:{COMMIT}",
        f"check_image.sh api {REPOSITORY}:{COMMIT} {COMMIT}",
        f"scan_image.sh {REPOSITORY}:{COMMIT}",
        "create-cred-config",
        "auth login",
        "docker push",
        "run deploy worker",
        "run deploy api",
        f"{TAGGED}/health",
        f"{TAGGED}/api/v1/status",
        WORKER_SHIFT,
        SHIFT,
    ]
    places = [position(fakes, part.replace("curl .*", "")) for part in order]
    assert places == sorted(places)
    assert SITE in texts(fakes)[-1]
    assert not called(fakes, RESTORE)
    assert not called(fakes, WORKER_RESTORE)
    # Nobody but the queue can call the worker, so nothing here tries to.
    assert not called(fakes, "---worker-")
    assert_signed_out(fakes)
    output = "".join(capfd.readouterr())
    assert ID_TOKEN not in output
    assert ACCESS_TOKEN not in output


def test_deploys_by_digest_without_traffic(fakes: FakePrograms) -> None:
    deploy.main()
    commands = [
        call for call in fakes.calls("gcloud") if call[1:3] == ["run", "deploy"]
    ]
    assert [command[3] for command in commands] == ["worker", "api"]
    for command, digest in zip(commands, (WORKER_DIGEST, DIGEST), strict=True):
        assert f"--image={digest}" in command
        assert "--no-traffic" in command
        assert "--tag=candidate" in command


@pytest.mark.parametrize("value", [None, "", "false"])
def test_without_a_worker_only_the_api_is_deployed(
    fakes: FakePrograms, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    """Until OpenTofu has made the worker, the site must still get its updates."""
    if value is None:
        monkeypatch.delenv("WORKER_ENABLED")
    else:
        monkeypatch.setenv("WORKER_ENABLED", value)
    deploy.main()
    assert called(fakes, SHIFT)
    assert not called(fakes, "nightshift/worker")
    assert not any("worker" in call for call in fakes.calls("gcloud"))


def test_signs_in_with_a_short_lived_token(fakes: FakePrograms) -> None:
    deploy.main()
    command = next(
        call for call in fakes.calls("gcloud") if "create-cred-config" in call
    )
    audience = "https%3A%2F%2Fiam.googleapis.com%2Fprojects%2F123456789012%2Flocations"
    assert PROVIDER in command
    for option in (
        "--service-account=deployer@example-project.iam.gserviceaccount.com",
        "--credential-source-type=json",
        "--credential-source-field-name=value",
        f"--credential-source-headers=Authorization=bearer {ID_TOKEN}",
    ):
        assert option in command
    url = next(part for part in command if part.startswith("--credential-source-url="))
    assert f"?api-version=2&audience={audience}" in url
    # The registry token goes through stdin, never as an argument.
    assert fakes.input("docker") == ACCESS_TOKEN
    assert not any(ACCESS_TOKEN in text for text in texts(fakes))


BEFORE_TRAFFIC = {
    "build fails": ("docker", docker(build=Rule("^build ", code=1))),
    "push fails": ("docker", docker(push=Rule("^push ", code=1))),
    "no digest": ("docker", docker(digest=Rule("^image inspect ", "other@sha256:1\n"))),
    "image check fails": ("check_image.sh", [Rule("", code=1)]),
    "scan fails": ("scan_image.sh", [Rule("", code=1)]),
    "sign-in fails": ("gcloud", gcloud(login=Rule("^auth login ", code=1))),
    "deploy fails": ("gcloud", gcloud(deploy=Rule("^run deploy ", code=1))),
    "worker fails": (
        "gcloud",
        gcloud(**{"worker deploy": Rule("^run deploy worker ", code=1)}),
    ),
    "no worker": (
        "gcloud",
        gcloud(**{"worker before": Rule("describe worker", code=1)}),
    ),
    "no service": ("gcloud", gcloud(before=Rule("services describe", code=1))),
    "not healthy": ("curl", curl(health=Rule(f"{TAGGED}/health$", answer(500, {})))),
    "hello image": ("curl", curl(health=Rule(f"{TAGGED}/health$", "<html>\n200"))),
    "no answer": ("curl", curl(health=Rule(f"{TAGGED}/health$", "\n000", code=7))),
    "unsigned is accepted": (
        "curl",
        curl(unsigned=Rule(f"{TAGGED}/api/v1/status$", site())),
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", BEFORE_TRAFFIC)
def test_a_failure_before_the_shift_moves_no_traffic(
    fakes: FakePrograms, name: str
) -> None:
    program, rules = BEFORE_TRAFFIC[name]
    fakes.add(program, *rules)
    fails(fakes, ".")
    assert not called(fakes, "update-traffic")
    if name in ("build fails", "image check fails", "scan fails"):
        assert not called(fakes, "create-cred-config")
        assert not called(fakes, "docker push")


AFTER_SHIFT = {
    "another commit": site(commit="abcdef0"),
    "database down": site(database="unavailable", revision=None),
    "site down": answer(502, {}),
    "not json": "<html>\n200",
}


@pytest.mark.parametrize("name", AFTER_SHIFT)
def test_a_failure_after_the_shift_restores_the_old_revision(
    fakes: FakePrograms, name: str
) -> None:
    fakes.add("curl", *curl(public=Rule(f"{SITE}/api/v1/status$", AFTER_SHIFT[name])))
    fails(fakes, "public site")
    assert position(fakes, SHIFT) < position(fakes, RESTORE)
    # Both go back, so an old API never talks to a new worker for long.
    assert position(fakes, RESTORE) < position(fakes, WORKER_RESTORE)


def test_a_failed_shift_is_also_undone(fakes: FakePrograms) -> None:
    fakes.add("gcloud", *gcloud(shift=Rule(SHIFT, code=1)))
    fails(fakes, ".")
    assert called(fakes, RESTORE)
    assert called(fakes, WORKER_RESTORE)


def test_a_failed_shift_of_the_worker_leaves_the_api_alone(
    fakes: FakePrograms,
) -> None:
    fakes.add("gcloud", *gcloud(**{"worker shift": Rule(WORKER_SHIFT, code=1)}))
    fails(fakes, ".")
    assert called(fakes, WORKER_RESTORE)
    assert not called(fakes, SHIFT)


def test_a_split_is_restored_as_it_was(fakes: FakePrograms) -> None:
    before = service(
        {"revisionName": OLD, "percent": 90},
        {"revisionName": "api-00000-abc", "percent": 10},
        {"revisionName": "api-00009-tag", "tag": "x", "url": TAGGED},
    )
    split = f"--to-revisions={OLD}=90,api-00000-abc=10"
    fakes.add(
        "gcloud",
        *gcloud(
            before=Rule("^run services describe api ", before, times=1),
            restore=Rule(split),
        ),
    )
    fakes.add("curl", *curl(public=Rule(f"{SITE}/api/v1/status$", answer(502, {}))))
    fails(fakes, "public site")
    assert called(fakes, split)


def test_a_failed_rollback_says_what_to_run(fakes: FakePrograms) -> None:
    fakes.add("gcloud", *gcloud(restore=Rule(RESTORE, code=1)))
    fakes.add("curl", *curl(public=Rule(f"{SITE}/api/v1/status$", answer(502, {}))))
    fails(fakes, f"ROLLBACK FAILED.*update-traffic api.*{RESTORE}")


def test_a_slow_start_is_tried_again(fakes: FakePrograms) -> None:
    slow = Rule(f"{TAGGED}/health$", "\n503", times=2)
    fakes.add("curl", slow, *curl())
    deploy.main()
    assert called(fakes, SHIFT)


@pytest.mark.parametrize("revision", ["0000", None])
def test_stops_before_building_if_the_schema_differs(
    fakes: FakePrograms, revision: str | None
) -> None:
    live = Rule(f"{SITE}/api/v1/status$", site(revision=revision))
    fakes.add("curl", live)
    fails(fakes, "make prod-migrate")
    assert fakes.calls("docker") == fakes.calls("gcloud") == []


def test_stops_if_the_live_schema_cannot_be_read(fakes: FakePrograms) -> None:
    fakes.add("curl", Rule(f"{SITE}/api/v1/status$", answer(502, {})))
    fails(fakes, "live schema")
    assert fakes.calls("docker") == []


def test_reads_the_newest_migration() -> None:
    files = sorted(path.name for path in deploy.MIGRATIONS.glob("0*.py"))
    assert deploy.newest_migration() == files[-1].partition("_")[0]


def test_two_newest_migrations_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, previous in {"0001": "None", "0002": '"0001"', "0003": '"0001"'}.items():
        text = f'revision = "{name}"\ndown_revision = {previous}\n'
        (tmp_path / f"{name}_x.py").write_text(text)
    monkeypatch.setattr(deploy, "MIGRATIONS", tmp_path)
    with pytest.raises(deploy.DeployError, match="one newest migration"):
        deploy.newest_migration()
    (tmp_path / "0003_x.py").write_text('revision = "0003"\ndown_revision = "0002"\n')
    assert deploy.newest_migration() == "0003"


@pytest.mark.parametrize("value", [None, ""])
def test_without_a_public_address_only_the_public_checks_are_skipped(
    fakes: FakePrograms,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    value: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv("PUBLIC_URL")
    else:
        monkeypatch.setenv("PUBLIC_URL", value)
    deploy.main()
    assert "::warning::" in capfd.readouterr().out
    assert not called(fakes, SITE)
    assert called(fakes, f"{TAGGED}/health")
    assert called(fakes, SHIFT)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GITHUB_SHA", "main"),
        ("GCP_PROJECT_ID", "--impersonate"),
        ("GCP_SIGN_IN_PROVIDER", "projects/x"),
        ("WORKER_ENABLED", "yes"),
        ("PUBLIC_URL", "http://site.example.test"),
        ("PUBLIC_URL", "https://site.example.test/path"),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", "http://token.example.test"),
        ("ACTIONS_ID_TOKEN_REQUEST_TOKEN", ""),
    ],
)
def test_bad_settings_stop_everything(
    fakes: FakePrograms, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    fails(fakes, name)
    assert fakes.calls() == []


def test_a_stopped_job_rolls_back_and_signs_out(fakes: FakePrograms) -> None:
    """GitHub sends SIGINT and then SIGTERM to a job that is cancelled or too slow."""
    fakes.add("curl", *curl(public=Rule(f"{SITE}/api/v1/status$", answer(502, {}))))
    code = (
        "import sys, pathlib, deploy\n"
        "deploy.SCRIPTS = pathlib.Path(sys.argv[1])\n"
        "deploy.WAIT_S = 60.0\n"
        "deploy.run_as_program()\n"
    )
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", code, str(fakes.folder)],
        env={**os.environ, "PYTHONPATH": str(Path(deploy.__file__).parent)},
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 30
    while sum(SITE in text for text in texts(fakes)) < 2:
        assert time.monotonic() < deadline
        assert process.poll() is None
        time.sleep(0.05)
    process.send_signal(signal.SIGTERM)
    process.communicate(timeout=20)
    assert process.returncode != 0
    assert called(fakes, RESTORE)
    assert_signed_out(fakes)
