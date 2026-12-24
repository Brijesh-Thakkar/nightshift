"""Check the token that Cloud Tasks sends (SEC-05).

Cloud Run checks it too, before the request gets here. This is a second lock: a wrong
setting there, such as a service that anybody may call, must not open the worker.
"""

import json
import time
from collections.abc import Callable, Mapping

import httpx2
from google.auth import exceptions, jwt

ISSUER = "https://accounts.google.com"
CERTIFICATES = "https://www.googleapis.com/oauth2/v1/certs"
MAX_AGE_S = 3600.0
MAX_TOKEN = 8192
CLOCK_SKEW_S = 10

type Certificates = Callable[[], Mapping[str, str]]


class TokenRefused(Exception):
    """The caller isn't our queue. The message is for the log only."""


class CertificatesUnavailable(Exception):
    """Google's certificates can't be read now, so no token can be checked."""


class GoogleCertificates:
    """Google's current certificates, kept for an hour."""

    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self._transport = transport
        self._found: Mapping[str, str] = {}
        self._until = 0.0

    def __call__(self) -> Mapping[str, str]:
        if time.monotonic() < self._until:
            return self._found
        try:
            with httpx2.Client(
                timeout=5.0,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.get(CERTIFICATES)
            found = response.json() if response.status_code == 200 else None
        except httpx2.HTTPError, ValueError:
            found = None
        if not (
            isinstance(found, dict)
            and found
            and all(isinstance(item, str) for item in found.values())
        ):
            raise CertificatesUnavailable
        self._found, self._until = found, time.monotonic() + MAX_AGE_S
        return self._found


def check_token(
    header: str | None, *, audience: str, account: str, certificates: Certificates
) -> None:
    """Raise TokenRefused unless exactly our queue's account sent this to us."""
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > MAX_TOKEN:
        raise TokenRefused("no_token")
    try:
        # RS256 only. The library picks the algorithm from the certificate, and
        # these are RSA keys, so a token can't choose a weaker one.
        algorithm = jwt.decode_header(token).get("alg")  # type: ignore[no-untyped-call]
        if algorithm != "RS256":
            raise TokenRefused("wrong_algorithm")
        claims = jwt.decode(  # type: ignore[no-untyped-call]
            token,
            certs=dict(certificates()),
            audience=audience,
            clock_skew_in_seconds=CLOCK_SKEW_S,
        )
    except exceptions.GoogleAuthError, ValueError, json.JSONDecodeError:
        raise TokenRefused("invalid_token") from None
    if claims.get("iss") != ISSUER:
        raise TokenRefused("wrong_issuer")
    if claims.get("aud") != audience:
        raise TokenRefused("wrong_audience")
    if claims.get("email") != account or claims.get("email_verified") is not True:
        raise TokenRefused("wrong_account")
