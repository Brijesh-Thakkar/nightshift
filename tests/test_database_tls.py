"""The API's database connection verifies the server over TLS (SEC-19).

The bundled Postgres has no TLS, so a stub answers here. It speaks just enough of the
Postgres protocol to finish a TLS handshake, then refuses the login with a marker. The
client sees the marker only if it accepted the certificate.
"""

import os
import socket
import ssl
import struct
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

HOST = "db.example.test"
SSL_REQUEST = struct.pack("!II", 8, 80877103)
MARKER = "the stub finished the handshake"
CONNECT = """
import sys, psycopg
from nightshift_runs.database_url import has_verified_tls, parse_database_url
url = parse_database_url(sys.argv[1])
assert has_verified_tls(url)
try:
    psycopg.connect(url.set(drivername="postgresql").render_as_string(False))
except psycopg.OperationalError as error:
    print(error)
"""


def openssl(folder: Path, *arguments: str) -> None:
    subprocess.run(  # noqa: S603
        ["openssl", *arguments],  # noqa: S607
        cwd=folder,
        check=True,
        capture_output=True,
    )


def make_ca(folder: Path, name: str) -> Path:
    openssl(
        folder, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
        "-subj", f"/CN={name}", "-keyout", f"{name}.key", "-out", f"{name}.crt",
        "-addext", "basicConstraints=critical,CA:TRUE",
    )  # fmt: skip
    return folder / f"{name}.crt"


@pytest.fixture(scope="module")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Make a CA, a server certificate signed by it, and an unrelated CA."""
    folder = tmp_path_factory.mktemp("tls")
    make_ca(folder, "right")
    make_ca(folder, "wrong")
    (folder / "extensions").write_text(f"subjectAltName=DNS:{HOST}\n")
    openssl(
        folder, "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={HOST}",
        "-keyout", "server.key", "-out", "server.csr",
    )  # fmt: skip
    openssl(
        folder, "x509", "-req", "-in", "server.csr", "-CA", "right.crt",
        "-CAkey", "right.key", "-CAcreateserial", "-days", "2",
        "-extfile", "extensions", "-out", "server.crt",
    )  # fmt: skip
    return folder


def answer(client: socket.socket, context: ssl.SSLContext) -> None:
    if client.recv(8) != SSL_REQUEST:
        return  # The client didn't ask for TLS, so it gets no marker.
    client.sendall(b"S")
    with context.wrap_socket(client, server_side=True) as secure:
        secure.recv(4096)
        fields = b"SFATAL\0VFATAL\0C28000\0M" + MARKER.encode() + b"\0\0"
        secure.sendall(b"E" + struct.pack("!I", len(fields) + 4) + fields)


@pytest.fixture(scope="module")
def port(certificates: Path) -> Iterator[int]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificates / "server.crt", certificates / "server.key")
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def serve() -> None:
            while True:
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                with client:
                    client.settimeout(10)
                    try:
                        answer(client, context)
                    except OSError:
                        pass  # The client hung up, which refusals do.

        threading.Thread(target=serve, daemon=True).start()
        yield listener.getsockname()[1]
        listener.shutdown(socket.SHUT_RDWR)


def connect(port: int, ca_file: Path | None, host: str = HOST) -> str:
    """Connect as the API does, in its own process, and return the error text."""
    url = (
        f"postgresql://user:unused@{host}:{port}/app"
        "?sslmode=verify-full&sslrootcert=system&hostaddr=127.0.0.1&connect_timeout=10"
    )
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("PG", "SSL_CERT_"))
    }
    if ca_file is not None:
        environment["SSL_CERT_FILE"] = str(ca_file)
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", CONNECT, url],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return result.stdout


def test_accepts_a_server_signed_by_the_ca_file(port: int, certificates: Path) -> None:
    assert MARKER in connect(port, certificates / "right.crt")


def test_refuses_a_server_signed_by_another_ca(port: int, certificates: Path) -> None:
    output = connect(port, certificates / "wrong.crt")
    assert "certificate verify failed" in output
    assert MARKER not in output


def test_refuses_every_server_without_the_ca_file(port: int) -> None:
    """The reason that the Dockerfile must set SSL_CERT_FILE."""
    output = connect(port, None)
    assert "certificate verify failed" in output
    assert MARKER not in output


def test_refuses_the_wrong_host_name(port: int, certificates: Path) -> None:
    output = connect(port, certificates / "right.crt", host="other.example.test")
    assert "does not match host name" in output
    assert MARKER not in output
