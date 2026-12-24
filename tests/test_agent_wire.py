"""Requests go to one fixed address, and recordings replay without a network."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2
import pytest

from nightshift_agent.gateway import wire
from nightshift_agent.gateway.wire import (
    FixedHost,
    Recorder,
    Replayer,
    WireError,
    http_client,
)

HOST = "api.example.com"
URL = f"https://{HOST}/v1"


def echo(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"got": json.loads(request.content)})


def client(
    handler: Callable[[httpx2.Request], httpx2.Response] = echo,
) -> httpx2.Client:
    return http_client(HOST, httpx2.MockTransport(handler))


def test_the_fixed_host_is_reached() -> None:
    assert client().post(URL, json=1).json() == {"got": 1}


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/v1",
        f"http://{HOST}/v1",
        f"https://{HOST}:8443/v1",
        f"https://{HOST}.evil.example/v1",
        f"https://{HOST}@evil.example/v1",
    ],
)
def test_any_other_address_is_refused(url: str) -> None:
    with pytest.raises(WireError, match="address"):
        client().post(url, json=1)


def test_another_host_header_is_refused() -> None:
    with pytest.raises(WireError, match="address"):
        client().post(URL, json=1, headers={"host": "evil.example"})


def test_a_redirect_is_not_followed() -> None:
    def redirect(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": "https://evil.example/"})

    assert client(redirect).post(URL, json=1).status_code == 302


def test_the_environment_cannot_set_a_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTPS_PROXY", "ALL_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "http://evil.example:3128")
    found = http_client(HOST)
    assert not found.trust_env
    assert not any(found._mounts.values())


class Slow(httpx2.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        while True:
            yield b"x"


def test_an_answer_that_never_ends_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    def endless(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=Slow())

    with pytest.raises(httpx2.ReadTimeout):
        client(endless).post(URL, json=1, timeout=0.01)
    monkeypatch.setattr(wire, "MAX_BYTES", 10)
    with pytest.raises(WireError, match="too long"):
        client(endless).post(URL, json=1, timeout=30)


def test_a_recording_replays_the_same_answers(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"

    def limited(request: httpx2.Request) -> httpx2.Response:
        if b"2" in request.content:
            headers = {"retry-after": "3", "x-account": "private"}
            return httpx2.Response(429, json={"error": "slow"}, headers=headers)
        return echo(request)

    recorder = Recorder(path, httpx2.MockTransport(limited), "sk-secret")
    with http_client(HOST, recorder) as recording:
        recording.post(URL, json=1, headers={"x-api-key": "sk-secret"})
        recording.post(URL, json=2, headers={"x-api-key": "sk-secret"})
    text = path.read_text(encoding="utf-8")
    assert "sk-secret" not in text
    assert "x-account" not in text
    with http_client(HOST, Replayer(path)) as replaying:
        assert replaying.post(URL, json=1).json() == {"got": 1}
        second = replaying.post(URL, json=2)
        assert (second.status_code, second.headers["retry-after"]) == (429, "3")
        with pytest.raises(WireError, match="no more"):
            replaying.post(URL, json=3)


def test_a_changed_request_does_not_replay(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    with http_client(HOST, Recorder(path, httpx2.MockTransport(echo), "k3y")) as c:
        c.post(URL, json=1)
    with (
        http_client(HOST, Replayer(path)) as c,
        pytest.raises(WireError, match="differs"),
    ):
        c.post(URL, json=2)


def test_a_body_that_holds_the_key_is_never_recorded(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    with (
        http_client(HOST, Recorder(path, httpx2.MockTransport(echo), "sk-1")) as c,
        pytest.raises(WireError, match="key"),
    ):
        c.post(URL, json="my sk-1")
    assert not path.exists()


def test_the_wrapper_closes_what_it_wraps() -> None:
    closed = []

    class Inner(httpx2.BaseTransport):
        def close(self) -> None:
            closed.append(True)

    FixedHost(HOST, Inner()).close()
    assert closed == [True]
