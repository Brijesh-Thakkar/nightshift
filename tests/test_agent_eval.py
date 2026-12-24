"""`run-agent`: budget, test-set protection, continuing, and what is saved.

All answers come from a scripted model, and all incidents are made up.
"""

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from agent_script import Script, ask, fake_gateway, requests_of, verdict
from test_results import add_incident, commit, git, lock, repo, results_in

from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.fake import answer
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.messages import Ending, Reply, Request
from nightshift_agent.pace import WINDOW_S, LocalPace
from nightshift_agent.store import FileStore
from nightshift_evals import __main__ as command
from nightshift_evals.agent_runner import run_system
from nightshift_evals.dataset import Split
from nightshift_evals.protection import LOG, load_allowed
from nightshift_evals.report import build_report
from nightshift_evals.results import load_results
from nightshift_evals.runs import Outcome
from nightshift_evals.scoring import Metric
from nightshift_evals.systems import SYSTEMS

__all__ = ["repo"]

ANSWER = ask(verdict("insufficient_evidence", unknowns=["Everything."]))
type Reaction = Callable[[Request], Reply | CallFailed]


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Callable[[Reaction], Gateway]:
    """Put a scripted model where the command would connect to a real one."""

    def use(script: Reaction) -> Gateway:
        gateway = fake_gateway(script)
        monkeypatch.setattr(command, "connect", lambda environment: gateway)
        return gateway

    return use


def run_agent(repo: Path, *extra: str, split: str = "dev", usd: str = "1") -> int:
    fast = ("--max-usd", usd, "--requests-per-minute", "0")
    return command.main(
        ["--repo", str(repo), "run-agent", "--split", split, *fast, *extra]
    )


ONE = ("--system", "b4-react")


def test_every_system_writes_a_complete_file(
    repo: Path, model: Callable[[Reaction], Gateway]
) -> None:
    model(Script([ANSWER]))
    # NightShift's ledger refuses this answer each time, so those runs fail.
    assert run_agent(repo, "--seeds", "2", "--max-usd", "2") == 0
    files = {f.system.name: f for f in map(load_results, results_in(repo))}
    assert files.keys() == SYSTEMS.keys()
    for name, file in files.items():
        assert file.system.model == "fake-1"
        assert file.system.prompt_sha256 == SYSTEMS[name].prompt_sha256
        assert file.system.confidence_is_probability
        assert file.seeds == (0, 1)
        for run in file.runs:
            assert run.agent is not None
            assert run.agent.calls[0].model == "fake-1"
            assert (run.usage.cost_usd or 0) > 0
    assert files["b4-react"].runs[0].read()[0] is Outcome.ANSWERED
    assert files["nightshift"].runs[0].read()[0] is Outcome.BUDGET_EXHAUSTED


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (answer(ending=Ending.REFUSAL), Outcome.REFUSAL),
        (
            CallFailed("HTTP 401 error", retry=False, maybe_charged=False),
            Outcome.PROVIDER_ERROR,
        ),
    ],
)
def test_failed_and_refused_runs_count_as_wrong(
    repo: Path,
    model: Callable[[Reaction], Gateway],
    reply: Reply | CallFailed,
    outcome: Outcome,
) -> None:
    model(Script([reply]))
    assert run_agent(repo, *ONE) == 0
    [scored] = load_results(results_in(repo)[0]).scored()
    assert scored.outcome is outcome
    assert scored.parts[Metric.AC1] == 0


def test_the_free_tier_is_paced_by_default(
    repo: Path, model: Callable[[Reaction], Gateway], monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[LocalPace | None] = []
    monkeypatch.setattr(
        command, "run_system", lambda *arguments: given.append(arguments[-1])
    )
    monkeypatch.setattr(command, "save_results", lambda *_: "nothing")
    model(Script([ANSWER]))
    arguments = ["--repo", str(repo), "run-agent", "--split", "dev", *ONE]
    assert command.main([*arguments, "--max-usd", "1"]) == 0
    assert isinstance(given[0], LocalPace)


def test_a_run_waits_until_the_one_before_no_longer_counts(
    repo: Path, model: Callable[[Reaction], Gateway]
) -> None:
    """Otherwise a run's place in the list would change its result."""
    clock = [0.0]
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        clock[0] += seconds

    pace = LocalPace(10, 200_000, lambda: clock[0])
    dataset, state = load_allowed(
        repo, repo / "bundles", Split.DEV, ["b4-react"], False
    )
    store = FileStore(repo / "store")
    gateway = model(Script([ANSWER]))
    run_system(SYSTEMS["b4-react"], gateway, dataset, state, store, 3, pace, sleep)
    assert waited == [0.0, WINDOW_S, WINDOW_S]


# The budget of the whole command


def test_a_budget_that_could_be_passed_stops_before_the_first_call(
    repo: Path, model: Callable[[Reaction], Gateway], capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = model(Script([ANSWER]))
    assert run_agent(repo, *ONE, "--seeds", "3", usd="0.29") == 1
    error = capsys.readouterr().err
    assert "3 runs could cost up to $0.30" in error
    assert "--max-usd is 0.29" in error
    assert requests_of(gateway) == []
    assert results_in(repo) == []
    assert run_agent(repo, *ONE, "--seeds", "3", usd="0.3") == 0


@pytest.mark.parametrize("usd", ["0", "-1", "nan", "inf", "x"])
def test_the_budget_is_a_real_amount(
    repo: Path, model: Callable[[Reaction], Gateway], usd: str
) -> None:
    model(Script([ANSWER]))
    with pytest.raises(SystemExit):
        run_agent(repo, *ONE, usd=usd)


# Clear errors


def test_no_key(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("GEMINI_API_KEY", "NIGHTSHIFT_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert run_agent(repo) == 1
    assert "GEMINI_API_KEY isn't set" in capsys.readouterr().err


def test_no_incident(
    repo: Path, model: Callable[[Reaction], Gateway], capsys: pytest.CaptureFixture[str]
) -> None:
    model(Script([ANSWER]))
    assert run_agent(repo, split="validation") == 1
    assert "there are no incidents in" in capsys.readouterr().err


def test_the_made_up_model_can_never_be_chosen(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NIGHTSHIFT_LLM_MODEL", "fake-1")
    assert run_agent(repo) == 1
    assert "NIGHTSHIFT_LLM_MODEL" in capsys.readouterr().err


# The test set


def test_the_test_split_is_protected_like_before(
    repo: Path, model: Callable[[Reaction], Gateway], capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = model(Script([ANSWER]))
    lock(repo)
    assert run_agent(repo, *ONE, split="test") == 1
    assert "needs --allow-test-split" in capsys.readouterr().err
    # A run that can't start isn't logged as a look at the test set.
    assert run_agent(repo, *ONE, "--allow-test-split", split="test", usd="0.01") == 1
    assert not (repo / LOG).exists()
    assert requests_of(gateway) == []
    assert run_agent(repo, *ONE, "--allow-test-split", split="test") == 0
    [entry] = (repo / LOG).read_text().splitlines()
    assert json.loads(entry)["system"] == "b4-react"
    assert run_agent(repo, *ONE, "--allow-test-split", split="test") == 1
    assert "clean git tree" in capsys.readouterr().err


# Continuing


class Killed(BaseException):
    pass


def test_a_stopped_session_continues_without_paying_again(
    repo: Path, model: Callable[[Reaction], Gateway], capsys: pytest.CaptureFixture[str]
) -> None:
    add_incident(repo, "dev", "inc_dev2")
    calls = 0

    def dies(request: Request) -> Reply | CallFailed:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Killed
        return ANSWER

    model(dies)
    with pytest.raises(Killed):
        run_agent(repo, *ONE)
    found = re.search(r"--session (\S+)", capsys.readouterr().out)
    assert found is not None
    gateway = model(Script([ANSWER]))
    assert run_agent(repo, *ONE, "--session", found[1]) == 0
    assert len(requests_of(gateway)) == 1  # Only the second incident was asked.
    [path] = results_in(repo)
    assert [run.read()[0] for run in load_results(path).runs] == [Outcome.ANSWERED] * 2
    # The session is only for continuing. A new command starts a new one.
    assert run_agent(repo, *ONE) == 0
    assert len(requests_of(gateway)) == 3


def test_a_session_belongs_to_one_version_of_the_code(
    repo: Path, model: Callable[[Reaction], Gateway], capsys: pytest.CaptureFixture[str]
) -> None:
    model(Script([ANSWER]))
    assert run_agent(repo, *ONE, "--session", "mine") == 0
    commit(repo, "results only")  # This changes no code, so the session stays valid.
    assert run_agent(repo, *ONE, "--session", "mine") == 0
    (repo / "packages").mkdir()
    (repo / "packages" / "x.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "packages")
    commit(repo, "change the code")
    assert run_agent(repo, *ONE, "--session", "mine") == 1
    assert "other code" in capsys.readouterr().err


def test_a_session_name_is_a_plain_name(
    repo: Path, model: Callable[[Reaction], Gateway]
) -> None:
    model(Script([ANSWER]))
    for name in ("../x", "a/b", ""):
        with pytest.raises(SystemExit):
            run_agent(repo, *ONE, "--session", name)


# The report


def test_the_report_shows_what_was_not_verified(
    repo: Path, model: Callable[[Reaction], Gateway]
) -> None:
    model(Script([ANSWER]))
    assert run_agent(repo, *ONE) == 0
    text = build_report(results_in(repo))
    assert "| not checked | 1 |" in text
    assert "| low confidence, not verified | 0 |" in text
