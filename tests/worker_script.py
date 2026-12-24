"""Everything a worker needs in a test or in `make dev`: a made-up incident, scripted
models, and tokens from a stand-in for Google.

The investigation runs in a new process, which gets a model by the name of a function
here. Nothing any of them says is ever a result.
"""

import datetime
import os
import signal
import sys
import time
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path

from agent_script import (
    CHANGES,
    LEDGER,
    MEASURE,
    NORMAL,
    Script,
    Turn,
    ask,
    edge,
    fake_gateway,
    review,
    submit,
)
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import crypt, jwt
from tool_incident import incident

from nightshift_agent.gateway.adapter import CallFailed, failed_status
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.messages import Reply, Request
from nightshift_worker.bundles import Pins, pins_text
from nightshift_worker.investigation import Job, run

AUDIENCE = "https://worker.example.test"
ACCOUNT = "tasks-invoker@example-project.iam.gserviceaccount.com"
MARK = "NIGHTSHIFT_TEST_MARK"  # A file that a scripted model uses to count its calls.

BAD = submit(propagation=[edge("inventory", "checkout", "ev_077")])
TURNS: list[Turn] = [
    ask(LEDGER),
    ask(CHANGES, MEASURE, NORMAL, MEASURE),
    ask(BAD),
    ask(submit()),
]
READER: list[Turn] = [review("weakened", 0.6)]


def calls_made() -> int:
    path = Path(os.environ[MARK])
    return len(path.read_text()) if path.exists() else 0


def _count() -> int:
    """Count a call before it is answered, as a provider's bill would."""
    with Path(os.environ[MARK]).open("a") as file:
        file.write("x")
    return calls_made()


def good() -> Gateway:
    script = Script(TURNS, READER)

    def answer(request: Request) -> Reply | CallFailed:
        _count()
        return script(request)

    return fake_gateway(answer)


def slow() -> Gateway:
    """Fast enough to watch, and slow enough to see it happen. For `make dev`."""
    script = Script(TURNS, READER)

    def answer(request: Request) -> Reply | CallFailed:
        time.sleep(0.7)
        return script(request)

    return fake_gateway(answer)


def dies_in_the_third_call() -> Gateway:
    script = Script(TURNS, READER)

    def answer(request: Request) -> Reply | CallFailed:
        if _count() == 3:
            os.kill(os.getpid(), signal.SIGKILL)
        return script(request)

    return fake_gateway(answer)


def always_dies() -> Gateway:
    def answer(request: Request) -> Reply | CallFailed:
        _count()
        os.kill(os.getpid(), signal.SIGKILL)
        raise AssertionError

    return fake_gateway(answer)


def hangs() -> Gateway:
    def answer(request: Request) -> Reply | CallFailed:
        _count()
        time.sleep(120)
        raise AssertionError

    return fake_gateway(answer)


def fails_twice() -> Gateway:
    """HTTP 429, then 500, then the usual answers."""
    script = Script(TURNS, READER)

    def answer(request: Request) -> Reply | CallFailed:
        failures = {1: 429, 2: 500}
        number = _count()
        if number in failures:
            return failed_status(failures[number], "overloaded", {"retry-after": "0"})
        return script(request)

    return fake_gateway(answer)


def always_fails() -> Gateway:
    def answer(request: Request) -> Reply | CallFailed:
        _count()
        return failed_status(500, "api_error", None)

    return fake_gateway(answer)


def lingers(job: Job) -> None:
    """An investigation whose process stays for a moment after its end."""
    code = run(job)
    time.sleep(1.5)
    sys.exit(code)


def write_incident(root: Path) -> tuple[Path, dict[str, str]]:
    """Write the made-up incident, and return its folder and its pin."""
    folder = incident().write(root)
    digest = sha256((folder / "manifest.json").read_bytes()).hexdigest()
    return folder, {folder.name: digest}


def write_pins(path: Path, pins: dict[str, str]) -> Path:
    path.write_text(
        pins_text(Pins(release="bundles-1", incidents=pins)), encoding="utf-8"
    )
    return path


class StandInGoogle:
    """Signs tokens like Google's, with a key that exists only here."""

    def __init__(self) -> None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stand-in")])
        now = datetime.datetime.now(datetime.UTC)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        private = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self._signer = crypt.RSASigner.from_string(private, "k1")  # type: ignore[no-untyped-call]
        self._certificate = certificate.public_bytes(
            serialization.Encoding.PEM
        ).decode()

    def certificates(self) -> Mapping[str, str]:
        return {"k1": self._certificate}

    def token(self, **changes: object) -> str:
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": AUDIENCE,
            "email": ACCOUNT,
            "email_verified": True,
            "sub": "1",
            "iat": now,
            "exp": now + 3600,
            **changes,
        }
        encoded: bytes = jwt.encode(self._signer, claims)  # type: ignore[no-untyped-call]
        return encoded.decode()
