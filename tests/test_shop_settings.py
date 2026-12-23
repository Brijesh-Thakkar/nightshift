"""The shop's settings and feature flags."""

import io
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from nightshift_shop.flags import FlagStore
from nightshift_shop.logs import ShopLog
from nightshift_shop.settings import DatabaseSettings, ServiceSettings, config_digest


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOP_PORT", "9001")
    monkeypatch.setenv("SHOP_VERSION", "2.0.1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    settings = ServiceSettings()
    assert (settings.port, settings.version) == (9001, "2.0.1")
    assert str(settings.otlp_endpoint) == "http://collector:4318/"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SHOP_PORT", "0"),
        ("SHOP_VERSION", "not a version"),
        ("SHOP_UPSTREAM_ATTEMPTS", "100"),
        ("SHOP_UPSTREAM_TIMEOUT_S", "0"),
    ],
)
def test_refuses_an_unsafe_value(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        ServiceSettings()


def test_a_bad_database_url_is_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHOP_DATABASE_URL", "mysql://user:hunter2@host/db")
    with pytest.raises(ValidationError) as caught:
        DatabaseSettings()
    assert "hunter2" not in str(caught.value)


def test_the_digest_follows_the_settings_but_not_the_password() -> None:
    def digest(url: str, size: int = 4) -> str:
        return config_digest(
            DatabaseSettings.model_validate({"database_url": url, "pool_size": size})
        )

    first = digest("postgresql://a:one@host/db")
    assert first == digest("postgresql://a:two@host/db")
    assert first != digest("postgresql://a:one@host/db", size=5)


@pytest.fixture
def stream() -> io.StringIO:
    return io.StringIO()


def store(path: Path | None, stream: io.StringIO) -> FlagStore:
    return FlagStore(path, ShopLog("payment", "1", stream))


def events(stream: io.StringIO) -> list[tuple[str, dict[str, object]]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [(line["event"], line["fields"]) for line in lines]


def test_flags_are_off_without_a_file(stream: io.StringIO) -> None:
    flags = store(None, stream)
    flags.refresh()
    assert flags.current.payment_fallback is False
    assert events(stream) == []


def test_a_changed_file_is_read_again_and_logged(
    tmp_path: Path, stream: io.StringIO
) -> None:
    path = tmp_path / "flags.json"
    path.write_text('{"payment_fallback": false}')
    flags = store(path, stream)
    flags.refresh()
    flags.refresh()
    assert events(stream) == []
    path.write_text('{"payment_fallback": true}')
    flags.refresh()
    flags.refresh()
    assert flags.current.payment_fallback is True
    changed = {"flag": "payment_fallback", "old_value": False, "new_value": True}
    assert events(stream) == [("flag_changed", changed)]


def test_a_replaced_link_is_followed(tmp_path: Path, stream: io.StringIO) -> None:
    """Kubernetes swaps a symbolic link when a mounted file changes."""
    for name, value in (("one", "false"), ("two", "true")):
        (tmp_path / name).write_text(f'{{"payment_fallback": {value}}}')
    path = tmp_path / "flags.json"
    path.symlink_to("one")
    flags = store(path, stream)
    flags.refresh()
    (tmp_path / "new").symlink_to("two")
    (tmp_path / "new").replace(path)
    flags.refresh()
    assert flags.current.payment_fallback is True


@pytest.mark.parametrize(
    "content", ["", "[]", '{"payment_fallback": "yes"}', '{"unknown": true}', None]
)
def test_an_unusable_file_keeps_the_last_values(
    tmp_path: Path, stream: io.StringIO, content: str | None
) -> None:
    path = tmp_path / "flags.json"
    path.write_text('{"payment_fallback": true}')
    flags = store(path, stream)
    flags.refresh()
    if content is None:
        path.unlink()
    else:
        path.write_text(content)
    flags.refresh()
    flags.refresh()
    assert flags.current.payment_fallback is True
    assert [event for event, _ in events(stream)].count("flags_unreadable") == 1
