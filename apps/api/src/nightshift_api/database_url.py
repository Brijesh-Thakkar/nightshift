"""Parse database URLs without ever repeating them in an error message."""

from sqlalchemy import URL, make_url

DRIVER = "postgresql+psycopg"


class DatabaseUrlError(ValueError):
    """The database URL is unusable. The message never contains the URL."""


def parse_database_url(raw: str) -> URL:
    """Return the URL with the psycopg driver set."""
    try:
        url = make_url(raw)
    except Exception:  # The original message can quote part of the URL.
        raise DatabaseUrlError("not a valid database URL") from None
    if url.drivername not in ("postgresql", DRIVER):
        raise DatabaseUrlError("must start with postgresql://")
    return url.set(drivername=DRIVER)


def has_verified_tls(url: URL) -> bool:
    """Check that the server certificate and host name are verified (SEC-19).

    A repeated parameter is parsed as a tuple, so it never equals the wanted text.
    """
    return (
        url.query.get("sslmode") == "verify-full"
        and url.query.get("sslrootcert") == "system"
    )


def is_unix_socket(url: URL) -> bool:
    """Check that the URL can reach nothing but one local socket.

    Any other parameter is refused, because `hostaddr` or `service` could name a
    remote server. So could a second host after a comma.
    """
    host = url.query.get("host")
    return (
        url.host is None
        and set(url.query) == {"host"}
        and isinstance(host, str)
        and host.startswith("/")
        and "," not in host
    )
