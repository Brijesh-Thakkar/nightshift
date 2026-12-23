"""The smoke test's own logic, with a fake cluster. Only CI runs it for real."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_programs import FakePrograms, Rule

import smoke
from cluster import Lab
from kubectl import Kubectl, LabError
from nightshift_core.components import ComponentId
from smoke import Check, CheckFailed, Smoke, find_words, poll, run_checks, table


@pytest.fixture
def programs(tmp_path: Path) -> FakePrograms:
    return FakePrograms(tmp_path / "bin")


@pytest.fixture
def test(programs: FakePrograms, tmp_path: Path) -> Smoke:
    folder, state = programs.folder, tmp_path / "state"
    state.mkdir()
    (state / "kubeconfig").write_text("x")
    kubectl = Kubectl(folder / "kubectl", state / "kubeconfig")
    return Smoke(Lab(str(folder / "docker"), folder / "kind", kubectl, state))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(smoke, "sleep", sleep)
    monkeypatch.setattr(smoke, "clock", lambda: now[0])


def failing(message: str) -> Callable[[], str]:
    def check() -> str:
        raise CheckFailed(message)

    return check


def crashing() -> str:
    raise KeyError("data")


def test_one_failure_does_not_stop_the_other_checks() -> None:
    results = run_checks(
        [
            Check("first", failing("too | slow\nsecond line")),
            Check("second", crashing),
            Check("third", lambda: "fine"),
        ]
    )
    assert [result.passed for result in results] == [False, False, True]
    text = table(results)
    assert "| first | **failed** | too \\| slow second line |" in text
    assert "KeyError" in text
    assert "| third | passed | fine |" in text


def test_polling_ends_with_the_last_answer() -> None:
    answers = iter([1, 2, 3, 4])
    assert poll(10, lambda: next(answers), lambda value: value == 3) == 3
    with pytest.raises(CheckFailed, match="after 6 s: 9"):
        poll(6, lambda: 9, lambda value: value == 3)


def test_polling_survives_a_short_outage() -> None:
    answers: list[int | LabError] = [LabError("GET /: refused"), 3]

    def read() -> int:
        answer = answers.pop(0)
        if isinstance(answer, LabError):
            raise answer
        return answer

    assert poll(10, read, lambda value: value == 3) == 3


@pytest.mark.parametrize(("seconds", "passed"), [(359.0, True), (361.0, False)])
def test_the_start_has_a_limit(test: Smoke, seconds: float, passed: bool) -> None:
    ready = {"seconds": seconds, "steps": {"Services": 40}}
    (test.lab.state / "ready.json").write_text(json.dumps(ready))
    [result] = run_checks([Check("start", test.start_time)])
    assert result.passed is passed


def test_a_blocked_connection_must_really_be_blocked(
    test: Smoke, programs: FakePrograms
) -> None:
    allowed = Rule("(?s)deployment/catalog .* postgres 5432", "open\n")
    programs.add("kubectl", allowed, Rule("exec", "blocked\n"))
    assert "blocked" in test.network()
    programs.add("kubectl", Rule("exec", "open\n"))
    with pytest.raises(CheckFailed, match="cart to postgres"):
        test.network()


def test_a_service_must_not_reach_the_kubernetes_api(
    test: Smoke, programs: FakePrograms
) -> None:
    programs.add(
        "kubectl",
        Rule("(?s)deployment/catalog .* postgres 5432", "open\n"),
        Rule("(?s)deployment/cart .* kubernetes.default 443", "open\n"),
        Rule("exec", "blocked\n"),
    )
    with pytest.raises(CheckFailed, match="cart to kubernetes.default"):
        test.network()


def test_nothing_is_proved_if_no_connection_works(
    test: Smoke, programs: FakePrograms
) -> None:
    """Then everything looks blocked, also with no policy at all."""
    programs.add("kubectl", Rule("exec", "blocked\n"))
    with pytest.raises(CheckFailed, match="catalog to postgres"):
        test.network()


def test_an_unknown_name_is_not_a_blocked_connection(
    test: Smoke, programs: FakePrograms
) -> None:
    allowed = Rule("(?s)deployment/catalog .* postgres 5432", "open\n")
    programs.add("kubectl", allowed, Rule("exec", "unknown name\n"))
    with pytest.raises(CheckFailed, match="unknown name"):
        test.network()


def test_a_lost_event_is_found(test: Smoke, programs: FakePrograms) -> None:
    programs.add(
        "kubectl",
        Rule("psql", "a\nb\nc\n"),
        Rule("redis-cli", "notification:a\nnotification:c\n"),
    )
    assert test.not_notified() == {"b"}


@pytest.mark.parametrize(
    ("current", "disk", "passed"),
    [(4 << 30, 3 << 30, True), (9 << 30, 3 << 30, False), (4 << 30, 9 << 30, False)],
)
def test_the_budget_is_enforced(
    test: Smoke, programs: FakePrograms, current: int, disk: int, passed: bool
) -> None:
    programs.add(
        "docker",
        Rule("memory", f"{current}\nanon 5\ninactive_file 1000\n"),
        Rule("du ", f"{disk // 2}\t/\n{disk // 2}\t/var/lib/containerd\n"),
        Rule("image inspect", "200000000\n"),
    )
    test.memory.sample()
    [result] = run_checks([Check("budget", test.budget)])
    assert result.passed is passed, result.detail


def test_no_sample_is_a_failure(test: Smoke, programs: FakePrograms) -> None:
    programs.add("docker", Rule("", code=1))
    test.memory.sample()
    with pytest.raises(CheckFailed, match="memory"):
        test.budget()


def test_words_are_found_with_their_place() -> None:
    found = find_words({"pod cart": "all good", "config x": "a chaos b"})
    assert found == ["config x: chaos"]


def test_secrets_are_not_read(test: Smoke, programs: FakePrograms) -> None:
    programs.add(
        "kubectl",
        Rule("api-resources", "pods\nsecrets\nconfigmaps\nevents.events.k8s.io\n"),
        Rule("get ", json.dumps({"items": []})),
    )
    test.objects()
    [call] = [call for call in programs.calls("kubectl") if "get" in call]
    assert "pods,configmaps" in call


def test_metrics_are_wanted_from_every_component() -> None:
    assert set(smoke.COMPONENTS) == set(ComponentId)


def test_the_provider_comes_back_even_if_the_check_fails(
    test: Smoke, monkeypatch: pytest.MonkeyPatch
) -> None:
    scaled: list[int] = []

    def scale(replicas: int) -> str:
        scaled.append(replicas)
        return "chg_1"

    monkeypatch.setattr(test, "scale_provider", scale)
    monkeypatch.setattr(test, "checkout_alerts", lambda: 0)
    monkeypatch.setattr(test, "recorded", lambda _: True)
    with pytest.raises(CheckFailed):
        test.provider_outage()
    assert scaled == [0, 1]
