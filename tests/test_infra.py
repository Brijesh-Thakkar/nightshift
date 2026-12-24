"""Checks on what the infrastructure code must never contain (SEC-07, SEC-08).

infra/tests/ checks the values that are there. It can't notice a resource that somebody
adds, so this compares the whole list.
"""

import re
import subprocess
from pathlib import Path

import pytest
from fake_programs import FakePrograms, Rule

ROOT = Path(__file__).resolve().parent.parent
INFRA = ROOT / "infra"
BOOTSTRAP = INFRA / "bootstrap.sh"

# Every resource that gives somebody access. A new one needs a change here too.
ACCESS = {
    "google_cloud_run_v2_service_iam_member.deployer_updates_worker",
    "google_cloud_run_v2_service_iam_member.tasks_call_worker",
    "google_cloud_tasks_queue_iam_member.api_adds_runs",
    "google_secret_manager_secret_iam_member.worker_runtime",
    "google_service_account_iam_member.api_uses_tasks_invoker",
    "google_service_account_iam_member.deployer_uses_worker_runtime",
    "google_service_account_iam_member.queue_uses_tasks_invoker",
    "google_artifact_registry_repository_iam_member.deployer",
    "google_cloud_run_v2_service_iam_member.deployer",
    "google_cloud_run_v2_service_iam_member.public",
    "google_secret_manager_secret_iam_member.api_runtime",
    "google_service_account_iam_member.deployer_uses_runtime",
    "google_service_account_iam_member.github_is_deployer",
}
ROLES = {
    "roles/cloudtasks.enqueuer",
    "roles/artifactregistry.writer",
    "roles/iam.serviceAccountUser",
    "roles/iam.workloadIdentityUser",
    "roles/run.developer",
    "roles/run.invoker",
    "roles/secretmanager.secretAccessor",
}


def code() -> str:
    """Return all the OpenTofu code, without comments."""
    files = sorted(INFRA.glob("*.tf"))
    assert files
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return "\n".join(lines)


def resources() -> set[str]:
    found = re.findall(r'^resource "(\w+)" "(\w+)"', code(), re.MULTILINE)
    return {f"{kind}.{name}" for kind, name in found}


def test_access_is_exactly_the_expected_list() -> None:
    assert {name for name in resources() if "_iam_" in name} - {
        "google_iam_workload_identity_pool.github",
        "google_iam_workload_identity_pool_provider.github",
    } == ACCESS


def test_roles_are_exactly_the_expected_list() -> None:
    """No basic role, such as owner or editor, and no wide one."""
    assert set(re.findall(r'"(roles/[^"]+)"', code())) == ROLES
    assert "custom_role" not in code()


def test_no_key_and_no_secret_value() -> None:
    kinds = {name.partition(".")[0] for name in resources()}
    assert "google_service_account_key" not in kinds
    # A version resource would put the secret value into the state file.
    assert not {kind for kind in kinds if "secret_version" in kind}
    assert not re.search(r'^data "', code(), re.MULTILINE)
    assert not re.search(r"^module ", code(), re.MULTILINE)


def test_the_workflow_owns_the_image_and_the_traffic() -> None:
    blocks = re.findall(r"ignore_changes = \[\n(.*?)\n\s*\]", code(), re.DOTALL)
    assert len(blocks) == 2  # The API and the worker.
    for block in blocks:
        assert {item.strip() for item in block.split(",") if item.strip()} == {
            "client",
            "client_version",
            "template[0].containers[0].image",
            "traffic",
        }


def test_only_the_api_is_public() -> None:
    assert code().count("allUsers") == 1
    assert "allAuthenticatedUsers" not in code()
    assert code().count('"INGRESS_TRAFFIC_ALL"') == 1


def test_the_secrets_stay_within_the_free_six() -> None:
    names = re.findall(
        r'secret_id = each.key|toset\(\[("[a-z-]+", "[a-z-]+")\]\)', code()
    )
    assert sum(len(name.split(",")) for name in names if name) == 4


def test_the_state_bucket_name_is_not_in_the_code() -> None:
    backend = re.search(r'backend "gcs" \{(.*?)\}', code(), re.DOTALL)
    assert backend
    assert "bucket" not in backend[1]


def test_outputs_hold_no_secret() -> None:
    names = set(re.findall(r'^output "(\w+)"', code(), re.MULTILINE))
    assert names == {"deployer", "image_repository", "service_url", "sign_in_provider"}


BUCKET = "example-project-tofu-state"


def run_bootstrap(
    fakes: FakePrograms, *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [str(BOOTSTRAP), *arguments],
        env={"PATH": f"{fakes.folder}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("exists", [False, True])
def test_bootstrap_makes_a_private_bucket_and_can_run_again(
    tmp_path: Path, exists: bool
) -> None:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add(
        "gcloud",
        Rule("^services enable "),
        Rule("^storage buckets list ", f"{BUCKET}\n" if exists else ""),
        Rule("^storage buckets create "),
        Rule("^storage buckets update "),
        Rule("^storage buckets describe .*location", "US-EAST1\n"),
    )
    result = run_bootstrap(fakes, "example-project")
    assert result.returncode == 0, result.stderr
    calls = [" ".join(call) for call in fakes.calls()]
    created = [call for call in calls if "buckets create" in call]
    assert len(created) == (0 if exists else 1)
    for call in created:
        assert "--location=us-east1" in call
        assert "--public-access-prevention" in call
        assert "--uniform-bucket-level-access" in call
    updated = next(call for call in calls if "buckets update" in call)
    for option in (
        f"gs://{BUCKET}",
        "--versioning",
        "--public-access-prevention",
        "--uniform-bucket-level-access",
    ):
        assert option in updated


def test_bootstrap_stops_if_the_bucket_is_elsewhere(tmp_path: Path) -> None:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add(
        "gcloud",
        Rule("^services enable "),
        Rule("^storage buckets list ", f"{BUCKET}\n"),
        Rule("^storage buckets describe .*location", "EU\n"),
    )
    assert run_bootstrap(fakes, "example-project").returncode != 0


@pytest.mark.parametrize("arguments", [[], ["Bad_Project"], ["a", "b"]])
def test_bootstrap_refuses_bad_arguments(tmp_path: Path, arguments: list[str]) -> None:
    fakes = FakePrograms(tmp_path / "bin")
    fakes.add("gcloud")
    assert run_bootstrap(fakes, *arguments).returncode != 0
    assert fakes.calls() == []
