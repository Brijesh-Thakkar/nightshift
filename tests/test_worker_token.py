"""Only our queue's account may start work (SEC-05)."""

import base64
import json
import time

import httpx2
import pytest
from worker_script import ACCOUNT, AUDIENCE, StandInGoogle

from nightshift_worker.google_token import (
    CERTIFICATES,
    CertificatesUnavailable,
    GoogleCertificates,
    TokenRefused,
    check_token,
)

GOOGLE = StandInGoogle()


def check(header: str | None, google: StandInGoogle = GOOGLE) -> None:
    check_token(
        header, audience=AUDIENCE, account=ACCOUNT, certificates=google.certificates
    )


def test_the_right_token_is_accepted() -> None:
    check(f"Bearer {GOOGLE.token()}")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"aud": "https://other.example.test"}, "invalid_token"),
        ({"aud": [AUDIENCE, "https://other.example.test"]}, "invalid_token"),
        ({"iss": "https://evil.example.test"}, "wrong_issuer"),
        ({"iss": None}, "wrong_issuer"),
        ({"email": "somebody@example-project.iam.gserviceaccount.com"},
         "wrong_account"),
        ({"email": ACCOUNT.upper()}, "wrong_account"),
        ({"email": None}, "wrong_account"),
        ({"email_verified": False}, "wrong_account"),
        ({"email_verified": "true"}, "wrong_account"),
        ({"iat": int(time.time()) - 7200, "exp": int(time.time()) - 3600},
         "invalid_token"),
        ({"iat": int(time.time()) + 3600, "exp": int(time.time()) + 7200},
         "invalid_token"),
    ],
)  # fmt: skip
def test_any_wrong_claim_is_refused(changes: dict[str, object], reason: str) -> None:
    with pytest.raises(TokenRefused) as caught:
        check(f"Bearer {GOOGLE.token(**changes)}")
    assert str(caught.value) == reason


def test_a_token_that_somebody_else_signed_is_refused() -> None:
    with pytest.raises(TokenRefused, match="invalid_token"):
        check(f"Bearer {StandInGoogle().token()}")


def unsigned(algorithm: str) -> str:
    def part(value: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    payload = GOOGLE.token().split(".")[1]
    return f"{part({'alg': algorithm, 'typ': 'JWT', 'kid': 'k1'})}.{payload}."


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Basic abc",
        "Bearer not-a-token",
        "Bearer a.b.c",
        "Bearer " + "a" * 9000,
        f"Bearer {unsigned('none')}",
        f"Bearer {unsigned('HS256')}",
        f"Bearer {unsigned('RS256')}",
        f"Bearer {GOOGLE.token()[:-4]}AAAA",
    ],
)
def test_anything_else_is_refused(header: str | None) -> None:
    with pytest.raises(TokenRefused):
        check(header)


def test_certificates_come_from_one_address_and_are_kept() -> None:
    asked: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        return httpx2.Response(200, json=dict(GOOGLE.certificates()))

    certificates = GoogleCertificates(httpx2.MockTransport(answer))
    assert certificates() == certificates() == GOOGLE.certificates()
    assert asked == [CERTIFICATES]


@pytest.mark.parametrize("body", ["[]", "{}", "not json", '{"k1": 1}'])
def test_unusable_certificates_are_no_certificates(body: str) -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, text=body))
    with pytest.raises(CertificatesUnavailable):
        GoogleCertificates(transport)()
