"""Settings are refused at startup when unsafe, and never reveal a secret."""

import pytest
from pydantic import SecretStr, ValidationError

from nightshift_api.settings import Environment, Settings, SettingsError, load_settings

SECRET = "do-not-print-me"  # noqa: S105  (a marker the tests search for)
BASE = f"postgresql://nightshift_api:{SECRET}@db.example.invalid/app"
KEY, PREVIOUS_KEY = "0f" * 32, "1e" * 32
COMMIT = "0123abc" * 5 + "45678"
VERIFIED = f"{BASE}?sslmode=verify-full&sslrootcert=system"


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("NIGHTSHIFT_API_ENVIRONMENT", "production")
    monkeypatch.setenv("NIGHTSHIFT_API_DATABASE_URL", VERIFIED)
    monkeypatch.setenv("NIGHTSHIFT_API_EDGE_HMAC_KEY", KEY)
    monkeypatch.setenv("NIGHTSHIFT_GIT_COMMIT", COMMIT)
    return monkeypatch


def test_accepts_verified_tls(environment: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert settings.environment is Environment.PRODUCTION
    assert settings.database_url.get_secret_value() == VERIFIED


@pytest.mark.parametrize(
    "url",
    [
        BASE,
        f"{BASE}?sslmode=require&sslrootcert=system",
        f"{BASE}?sslmode=verify-full",
        f"{BASE}?sslmode=verify-full&sslrootcert=/tmp/ca.crt",
        f"{BASE}?sslmode=verify-full&sslmode=disable&sslrootcert=system",
        f"mysql://user:{SECRET}@db.example.invalid/app",
        f"postgresql://user:{SECRET}@db.example.invalid:port/app",
        SECRET,
        "",
    ],
)
def test_refuses_an_unsafe_url_in_production(
    environment: pytest.MonkeyPatch, url: str
) -> None:
    environment.setenv("NIGHTSHIFT_API_DATABASE_URL", url)
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert "database_url" in str(caught.value)
    assert SECRET not in str(caught.value)
    # A chained error would still show the value in a traceback.
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_local_and_test_may_skip_tls(environment: pytest.MonkeyPatch) -> None:
    environment.setenv("NIGHTSHIFT_API_DATABASE_URL", BASE)
    for name in ("local", "test"):
        environment.setenv("NIGHTSHIFT_API_ENVIRONMENT", name)
        assert load_settings().environment == name


@pytest.mark.parametrize("name", ["ENVIRONMENT", "DATABASE_URL", "EDGE_HMAC_KEY"])
def test_required_settings_have_no_default(
    environment: pytest.MonkeyPatch, name: str
) -> None:
    environment.delenv(f"NIGHTSHIFT_API_{name}")
    with pytest.raises(SettingsError, match=name.lower()):
        load_settings()


@pytest.mark.parametrize("name", ["local", "test", "production"])
def test_no_environment_starts_without_a_signing_key(
    environment: pytest.MonkeyPatch, name: str
) -> None:
    environment.setenv("NIGHTSHIFT_API_ENVIRONMENT", name)
    environment.delenv("NIGHTSHIFT_API_EDGE_HMAC_KEY")
    with pytest.raises(SettingsError, match="edge_hmac_key"):
        load_settings()


@pytest.mark.parametrize("name", ["EDGE_HMAC_KEY", "EDGE_HMAC_PREVIOUS_KEY"])
@pytest.mark.parametrize(
    "key", ["", "0f" * 31, "0f" * 33, "zz" * 32, "0f" * 32 + "\n", " " + "0f" * 32]
)
def test_signing_keys_are_exactly_32_bytes(
    environment: pytest.MonkeyPatch, name: str, key: str
) -> None:
    environment.setenv(f"NIGHTSHIFT_API_{name}", key)
    with pytest.raises(SettingsError, match=name.lower()) as caught:
        load_settings()
    assert "0f0f" not in str(caught.value)


def test_the_previous_key_is_optional(environment: pytest.MonkeyPatch) -> None:
    assert load_settings().edge_keys() == (bytes.fromhex(KEY),)
    environment.setenv("NIGHTSHIFT_API_EDGE_HMAC_PREVIOUS_KEY", PREVIOUS_KEY)
    settings = load_settings()
    assert settings.edge_keys() == (bytes.fromhex(KEY), bytes.fromhex(PREVIOUS_KEY))
    assert KEY not in repr(settings)
    assert PREVIOUS_KEY not in repr(settings)


@pytest.mark.parametrize("commit", ["abcdef0", COMMIT])
def test_reads_the_commit(environment: pytest.MonkeyPatch, commit: str) -> None:
    environment.setenv("NIGHTSHIFT_GIT_COMMIT", commit)
    assert load_settings().git_commit == commit


@pytest.mark.parametrize(
    "commit",
    ["", "abcdef", "a" * 41, "ABCDEF0", "abcdefg", "abcdef0\n", "<b>abcdef0</b>"],
)
def test_refuses_a_commit_that_is_not_hex(
    environment: pytest.MonkeyPatch, commit: str
) -> None:
    environment.setenv("NIGHTSHIFT_GIT_COMMIT", commit)
    with pytest.raises(SettingsError, match="NIGHTSHIFT_GIT_COMMIT"):
        load_settings()


@pytest.mark.parametrize("name", ["local", "test"])
def test_the_commit_is_dev_when_not_set(
    environment: pytest.MonkeyPatch, name: str
) -> None:
    environment.setenv("NIGHTSHIFT_API_ENVIRONMENT", name)
    environment.delenv("NIGHTSHIFT_GIT_COMMIT")
    assert load_settings().git_commit == "dev"


def test_production_needs_a_real_commit(environment: pytest.MonkeyPatch) -> None:
    for value in ("dev", None):
        if value is None:
            environment.delenv("NIGHTSHIFT_GIT_COMMIT")
        else:
            environment.setenv("NIGHTSHIFT_GIT_COMMIT", value)
        with pytest.raises(SettingsError, match="NIGHTSHIFT_GIT_COMMIT"):
            load_settings()


def test_the_commit_has_only_one_name(environment: pytest.MonkeyPatch) -> None:
    environment.setenv("NIGHTSHIFT_API_GIT_COMMIT", COMMIT)
    with pytest.raises(SettingsError, match="NIGHTSHIFT_API_GIT_COMMIT"):
        load_settings()


def test_unknown_settings_are_refused(environment: pytest.MonkeyPatch) -> None:
    environment.setenv("NIGHTSHIFT_API_DATABSE_URL", SECRET)
    with pytest.raises(SettingsError, match="NIGHTSHIFT_API_DATABSE_URL") as caught:
        load_settings()
    assert SECRET not in str(caught.value)


def test_no_secret_in_repr_or_validation_errors() -> None:
    key = SecretStr(KEY)
    settings = Settings(
        environment=Environment.PRODUCTION,
        database_url=SecretStr(VERIFIED),
        edge_hmac_key=key,
        git_commit=COMMIT,
    )
    assert SECRET not in f"{settings!r} {settings!s} {settings.model_dump_json()}"
    with pytest.raises(ValidationError) as caught:
        Settings(
            environment=Environment.PRODUCTION,
            database_url=SecretStr(BASE),
            edge_hmac_key=key,
            git_commit=COMMIT,
        )
    assert SECRET not in f"{caught.value} {caught.value!r}"
