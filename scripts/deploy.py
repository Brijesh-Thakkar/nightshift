"""Deploy the API and the worker to Cloud Run. Only the deploy workflow runs this.

The new versions first run without traffic. They get traffic only after they pass a
check, and the old versions get it back if the public site then looks wrong. Nobody can
call the worker from here, so for it Cloud Run's own start check has to be enough.

It uses only the standard library, so the deploy job installs no packages.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import NoReturn
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
MIGRATIONS = ROOT / "apps" / "api" / "migrations" / "versions"
REGION = "us-east1"
REGISTRY = f"{REGION}-docker.pkg.dev"
API, WORKER = "api", "worker"
TAG = "candidate"
TRIES = 10
WAIT_S = 6.0

PROVIDER = (
    r"projects/[0-9]+/locations/global/workloadIdentityPools/[a-z0-9-]+"
    r"/providers/[a-z0-9-]+"
)
HTTPS_ORIGIN = r"https://[a-z0-9.-]+"


class DeployError(RuntimeError):
    """The deploy stopped. The message holds no token."""


@dataclass(frozen=True)
class Settings:
    commit: str
    project: str
    provider: str
    public_url: str | None
    token_url: str
    token: str
    folder: Path
    worker: bool

    @property
    def services(self) -> tuple[str, ...]:
        # The worker first: it must understand what the new API sends.
        return (WORKER, API) if self.worker else (API,)

    def image(self, service: str) -> str:
        return f"{REGISTRY}/{self.project}/nightshift/{service}"


def read_settings() -> Settings:
    def read(name: str, pattern: str) -> str:
        value = os.environ.get(name, "")
        if not re.fullmatch(pattern, value):
            raise DeployError(f"{name} is missing or not valid")
        return value

    return Settings(
        commit=read("GITHUB_SHA", r"[0-9a-f]{40}"),
        project=read("GCP_PROJECT_ID", r"[a-z][a-z0-9-]{4,28}[a-z0-9]"),
        provider=read("GCP_SIGN_IN_PROVIDER", PROVIDER),
        public_url=read("PUBLIC_URL", f"(?:{HTTPS_ORIGIN})?") or None,
        token_url=read("ACTIONS_ID_TOKEN_REQUEST_URL", r"https://\S+"),
        token=read("ACTIONS_ID_TOKEN_REQUEST_TOKEN", r"[^\s,]+"),
        folder=Path(read("RUNNER_TEMP", r"/.+")) / "nightshift-deploy",
        worker=read("WORKER_ENABLED", "(?:true|false)?") == "true",
    )


def step(message: str) -> None:
    print(f"==> {message}", flush=True)


def run(*command: str, given: str | None = None, show: bool = False) -> str:
    """Run a program and return its output. A failure names only the program."""
    result = subprocess.run(  # noqa: S603  (fixed programs, no shell)
        command,
        input=given,
        stdin=subprocess.DEVNULL if given is None else None,
        stdout=None if show else subprocess.PIPE,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        name = " ".join([Path(command[0]).name, *command[1:3]][: 1 if given else 3])
        raise DeployError(f"{name} failed with code {result.returncode}")
    return result.stdout or ""


def newest_migration() -> str:
    """Return the revision that no other migration follows."""
    revisions, followed = set(), set()
    for path in MIGRATIONS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        revision = re.search(r'^revision = "(\w+)"$', text, re.MULTILINE)
        previous = re.search(r'^down_revision = (?:"(\w+)"|None)$', text, re.MULTILINE)
        if revision is None or previous is None:
            raise DeployError(f"can't read the revision in {path.name}")
        revisions.add(revision[1])
        followed.add(previous[1])
    newest = revisions - followed
    if len(newest) != 1:
        raise DeployError(f"there must be one newest migration, not {len(newest)}")
    return newest.pop()


def get(url: str) -> tuple[int, object]:
    """Return the status and the JSON body. Status 0 means that nothing answered."""
    result = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "curl", "--silent", "--max-time", "30", "--proto", "=https",
            "--header", "Cache-Control: no-cache",
            "--write-out", "\n%{http_code}", url,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )  # fmt: skip
    body, _, status = result.stdout.rpartition("\n")
    if result.returncode != 0 or not status.isdecimal():
        return 0, None
    try:
        return int(status), json.loads(body)
    except ValueError:
        return int(status), None


def read_status(settings: Settings) -> dict[str, object]:
    """Read the status through the public site. The API alone would refuse us."""
    status, body = get(f"{settings.public_url}/api/v1/status")
    return body if status == 200 and isinstance(body, dict) else {}


def check_schema(settings: Settings) -> None:
    """Stop if the database is not ready for this commit."""
    newest = newest_migration()
    live = read_status(settings)
    if not live:
        raise DeployError(
            "can't read the live schema revision from the public site. Repair the "
            "site first, or see docs/runbooks/rollback.md"
        )
    if live.get("schema_revision") != newest:
        raise DeployError(
            f"the live schema revision is {live.get('schema_revision')}, but this "
            f"commit needs {newest}. Run make prod-migrate, then run this job again"
        )


@contextmanager
def signed_in(settings: Settings) -> Iterator[None]:
    """Sign in with GitHub's short-lived token, and always delete what that wrote."""
    folder = settings.folder
    shutil.rmtree(folder, ignore_errors=True)
    try:
        folder.mkdir(mode=0o700)
        # Both programs would otherwise keep their sign-in in the home folder.
        os.environ["CLOUDSDK_CONFIG"] = str(folder / "gcloud")
        os.environ["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
        os.environ["CLOUDSDK_CORE_PROJECT"] = settings.project
        os.environ["DOCKER_CONFIG"] = str(folder / "docker")
        audience = quote(f"https://iam.googleapis.com/{settings.provider}", safe="")
        file = folder / "sign-in.json"
        account = f"deployer@{settings.project}.iam.gserviceaccount.com"
        run(
            "gcloud", "iam", "workload-identity-pools", "create-cred-config",
            settings.provider,
            f"--service-account={account}",
            f"--credential-source-url={settings.token_url}&audience={audience}",
            f"--credential-source-headers=Authorization=bearer {settings.token}",
            "--credential-source-type=json",
            "--credential-source-field-name=value",
            f"--output-file={file}",
        )  # fmt: skip
        run("gcloud", "auth", "login", f"--cred-file={file}")
        yield
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def sign_in_to_registry() -> None:
    token = run("gcloud", "auth", "print-access-token").strip()
    run(
        "docker", "login", "--username=oauth2accesstoken", "--password-stdin",
        f"https://{REGISTRY}", given=token,
    )  # fmt: skip


def push(settings: Settings, service: str) -> str:
    """Push the image and return its address by digest."""
    image = f"{settings.image(service)}:{settings.commit}"
    run("docker", "push", image, show=True)
    digests = run(
        "docker", "image", "inspect",
        "--format={{range .RepoDigests}}{{println .}}{{end}}", image,
    )  # fmt: skip
    pattern = re.escape(settings.image(service)) + r"@sha256:[0-9a-f]{64}"
    found = [line for line in digests.split() if re.fullmatch(pattern, line)]
    if len(found) != 1:
        raise DeployError("docker didn't give one digest for the pushed image")
    return found[0]


@dataclass(frozen=True)
class Live:
    """What the service runs now."""

    image: str
    shares: dict[str, int]
    candidate: str | None
    candidate_url: str | None


def describe(service: str) -> Live:
    output = run(
        "gcloud", "run", "services", "describe", service,
        f"--region={REGION}", "--format=json",
    )  # fmt: skip
    try:
        data = json.loads(output)
        traffic = data["status"]["traffic"]
        tagged: dict[str, str] = next(
            (item for item in traffic if item.get("tag") == TAG), {}
        )
        return Live(
            image=data["spec"]["template"]["spec"]["containers"][0]["image"],
            shares={
                item["revisionName"]: item["percent"]
                for item in traffic
                if item.get("percent")
            },
            candidate=tagged.get("revisionName"),
            candidate_url=tagged.get("url"),
        )
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise DeployError(f"can't read the service: {type(error).__name__}") from None


def traffic_command(service: str, shares: dict[str, int]) -> list[str]:
    split = ",".join(f"{revision}={share}" for revision, share in shares.items())
    return [
        "gcloud", "run", "services", "update-traffic", service,
        f"--region={REGION}", f"--to-revisions={split}",
    ]  # fmt: skip


def deploy_without_traffic(service: str, digest: str) -> tuple[str, str]:
    """Start the new version, and return its revision and its own address."""
    run(
        "gcloud", "run", "deploy", service, f"--region={REGION}",
        f"--image={digest}", "--no-traffic", f"--tag={TAG}",
    )  # fmt: skip
    live = describe(service)
    url = live.candidate_url or ""
    if live.image != digest or not live.candidate:
        raise DeployError("the new revision doesn't run the pushed image")
    if not re.fullmatch(HTTPS_ORIGIN, url):
        raise DeployError("the new revision has no address of its own")
    return live.candidate, url


def smoke_test(url: str) -> None:
    """Check the new version itself. It must be healthy and refuse us."""
    # Not /healthz: Cloud Run keeps some paths that end in "z" for itself.
    for attempt in range(TRIES):
        if attempt:
            time.sleep(WAIT_S)
        status, body = get(f"{url}/health")
        if status == 200 and body == {"status": "ok"}:
            break
    else:
        raise DeployError(f"/health of the new version answered {status}")
    status, _ = get(f"{url}/api/v1/status")
    if status != 401:
        raise DeployError(f"an unsigned request got {status} instead of 401")


def check_public_site(settings: Settings) -> None:
    for attempt in range(TRIES):
        if attempt:
            time.sleep(WAIT_S)
        live = read_status(settings)
        if (live.get("commit"), live.get("database")) == (settings.commit, "ok"):
            return
    raise DeployError(
        "the public site doesn't show this commit with a working database: "
        f"commit {live.get('commit')}, database {live.get('database')}"
    )


@contextmanager
def restored_on_failure(service: str, shares: dict[str, int]) -> Iterator[None]:
    """Give the traffic back to the old version if anything goes wrong inside."""
    try:
        yield
    except BaseException as error:
        step(f"Failed. Returning to the previous revision of {service}")
        command = traffic_command(service, shares)
        try:
            run(*command)
        except DeployError:
            raise DeployError(
                f"{error}. ROLLBACK FAILED. Run this now: {' '.join(command)}"
            ) from None
        raise


def build(settings: Settings, service: str) -> None:
    image = f"{settings.image(service)}:{settings.commit}"
    step(f"Building the image of {service}")
    run(
        "docker", "build", f"--file={ROOT / 'apps' / service / 'Dockerfile'}",
        f"--build-arg=GIT_COMMIT={settings.commit}", "--provenance=false",
        f"--tag={image}", str(ROOT), show=True,
    )  # fmt: skip
    step("Checking the image")
    run(str(SCRIPTS / "check_image.sh"), service, image, settings.commit, show=True)
    step("Scanning the image")
    run(str(SCRIPTS / "scan_image.sh"), image, show=True)


def main() -> None:
    settings = read_settings()
    if settings.public_url:
        step("Checking the live schema revision")
        check_schema(settings)
    else:
        print(
            "::warning::PUBLIC_URL is not set. The live schema revision and the "
            "public site are NOT checked.",
            flush=True,
        )

    if not settings.worker:
        print("::warning::WORKER_ENABLED is not true. Only the API is deployed.")
    for service in settings.services:
        build(settings, service)

    step("Signing in to Google Cloud")
    with signed_in(settings):
        step("Pushing the images")
        sign_in_to_registry()
        digests = {service: push(settings, service) for service in settings.services}
        before = {service: describe(service).shares for service in settings.services}
        if any(sum(shares.values()) != 100 for shares in before.values()):
            raise DeployError("can't tell which revision has the traffic now")
        step("Starting the new versions without traffic")
        revisions = {}
        for service, digest in digests.items():
            revisions[service], url = deploy_without_traffic(service, digest)
            if service == API:
                smoke_test(url)
        with ExitStack() as undo:
            for service, revision in revisions.items():
                step(f"Sending the traffic to {revision}")
                undo.enter_context(restored_on_failure(service, before[service]))
                run(*traffic_command(service, {revision: 100}))
            if settings.public_url:
                step("Checking the public site")
                check_public_site(settings)
    step(f"Done. {' and '.join(revisions.values())} run commit {settings.commit}")


def stop(number: int, frame: FrameType | None) -> NoReturn:
    # Ignore repeats, so that the rollback can finish.
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, signal.SIG_IGN)
    raise DeployError("the job was stopped")


def run_as_program() -> None:
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, stop)
    try:
        main()
    except DeployError as error:
        print(f"::error::{error}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    run_as_program()
