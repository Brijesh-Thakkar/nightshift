"""Whole investigations with a scripted model. Nothing here is a result."""

import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest
from agent_script import (
    CHANGES,
    LEDGER,
    MEASURE,
    NORMAL,
    WORK,
    Script,
    Turn,
    ask,
    edge,
    fake_gateway,
    is_review,
    new_toolbox,
    requests_of,
    review,
    submit,
    tool_results,
    verdict,
)
from bundle_builder import BundleBuilder, series, steady, step
from tool_incident import SERVICES

from nightshift_agent.budget import Limits
from nightshift_agent.gateway.adapter import CallFailed
from nightshift_agent.gateway.fake import answer
from nightshift_agent.gateway.gateway import Gateway
from nightshift_agent.gateway.messages import Ending, ModelTurn, Notice, UserText
from nightshift_agent.loop import MAX_FAILURES, investigate
from nightshift_agent.method import NIGHTSHIFT, Method, triage_opening
from nightshift_agent.prompts import load_prompt
from nightshift_agent.steps import RunResult, SecondRead, Stop, Verification
from nightshift_agent.store import MemoryStore, StoreError
from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import Verdict
from nightshift_telemetry.toolbox import Toolbox


class Bench:
    """Runs one investigation and keeps everything that a test may look at."""

    def __init__(
        self,
        turns: Sequence[Turn],
        reader: Sequence[Turn] = (),
        *,
        method: Method = NIGHTSHIFT,
        builder: BundleBuilder | None = None,
        in_order: bool = False,
        limits: Limits | None = None,
    ) -> None:
        self.gateway: Gateway = fake_gateway(Script(turns, reader, in_order=in_order))
        self.toolbox: Toolbox = new_toolbox(builder)
        self.store = MemoryStore()
        self.waits: list[float] = []
        self.now = 0.0
        self.result: RunResult = investigate(
            method,
            self.gateway,
            self.toolbox,
            self.store,
            "run-1",
            limits=limits,
            clock=lambda: self.now,
            sleep=self._sleep,
        )

    def _sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds

    @property
    def last_words(self) -> str:
        """Everything in the last request of the investigation."""
        mine = [r for r in requests_of(self.gateway) if not is_review(r)]
        return mine[-1].model_dump_json()


# The ways an investigation can go


def test_a_correct_diagnosis() -> None:
    bench = Bench([*WORK, ask(submit())])
    result = bench.result
    assert (result.stop, result.verification) == (Stop.ANSWERED, Verification.VERIFIED)
    assert result.second_read is SecondRead.DONE
    assert result.diagnosis is not None
    assert result.diagnosis.root_causes[0].component_id is ComponentId.INVENTORY
    assert result.raw_output == result.diagnosis.model_dump_json(by_alias=True)
    spent = result.spent
    assert (spent.turns, spent.tool_calls) == (4, 2 + 1 + 2 + 1 + 1)
    assert spent.cost_nano == sum(call.cost_nano for call in result.calls)
    assert spent.input_tokens == 4000
    assert [call.role.value for call in result.calls] == [
        "investigate", "investigate", "investigate", "second_read",
    ]  # fmt: skip


def test_no_fault() -> None:
    metrics = series("gateway", "latency_p95_ms", step(steady(100, 10), steady(130)))
    metrics += series("catalog", "latency_p95_ms", steady(30))
    metrics += series("inventory", "latency_p95_ms", steady(20))
    rejected = [
        {"component_id": "catalog", "reason": "Normal.", "evidence_ids": ["ev_004"]}
    ]
    turns = [ask(LEDGER), ask(CHANGES, NORMAL, MEASURE)]
    bench = Bench(
        [*turns, ask(verdict("no_fault", rejected_hypotheses=rejected))],
        builder=BundleBuilder(services=SERVICES, metrics=metrics),
    )
    assert bench.result.verification is Verification.VERIFIED
    assert bench.result.diagnosis is not None
    assert bench.result.diagnosis.verdict is Verdict.NO_FAULT


def test_insufficient_evidence_has_nothing_to_refute() -> None:
    bench = Bench([*WORK, ask(verdict("insufficient_evidence", unknowns=["Logs."]))])
    assert bench.result.verification is Verification.VERIFIED
    assert bench.result.second_read is SecondRead.NOT_DONE
    assert not any(is_review(request) for request in requests_of(bench.gateway))


def test_a_refusal_ends_the_run() -> None:
    bench = Bench([*WORK, answer(ending=Ending.REFUSAL)])
    assert (bench.result.stop, bench.result.diagnosis) == (Stop.REFUSAL, None)
    assert bench.result.raw_output is None
    assert len(bench.result.calls) == 3  # A refused request isn't sent again.


def failed(status: int = 503, **changes: Any) -> CallFailed:  # noqa: ANN401
    fields: dict[str, Any] = {"retry": True, "maybe_charged": False, **changes}
    return CallFailed(f"HTTP {status} error", **fields)


def test_an_outage_ends_as_a_provider_error() -> None:
    bench = Bench([failed()])
    assert bench.result.stop is Stop.PROVIDER_ERROR
    assert bench.result.detail == "HTTP 503 error"
    assert bench.waits == [2, 8]
    assert [call.outcome for call in bench.result.calls] == ["error"] * MAX_FAILURES
    assert (bench.result.spent.turns, bench.result.spent.cost_nano) == (0, 0)


def test_a_short_outage_is_survived() -> None:
    bench = Bench([failed(after=5.0), *WORK, ask(submit())], in_order=True)
    assert bench.result.stop is Stop.ANSWERED
    assert bench.waits == [5]


def test_an_error_that_will_not_go_away_is_not_retried() -> None:
    bench = Bench([failed(401, retry=False)])
    assert (bench.result.stop, bench.waits) == (Stop.PROVIDER_ERROR, [])


def test_a_wait_longer_than_the_time_left_is_not_started() -> None:
    bench = Bench([failed(after=1000.0)])
    assert (bench.result.stop, bench.waits) == (Stop.PROVIDER_ERROR, [])


def test_lost_calls_that_eat_the_budget_are_still_an_outage() -> None:
    bench = Bench([failed(maybe_charged=True)], limits=Limits(output_tokens=7000))
    assert bench.result.stop is Stop.PROVIDER_ERROR
    assert bench.result.spent.output_tokens > 0


def test_endless_repeated_calls_run_out_of_turns() -> None:
    bench = Bench([ask(MEASURE)])
    assert bench.result.stop is Stop.BUDGET_EXHAUSTED
    assert bench.result.detail == "turns"
    assert bench.result.spent.turns == 18
    # The query itself ran once. Every other time the model got the earlier ID.
    assert len(bench.toolbox.evidence) == 3
    assert "It wasn't run again" in bench.last_words


def test_too_many_tool_calls_at_once() -> None:
    bench = Bench([ask(*[MEASURE] * 60)])
    assert (bench.result.stop, bench.result.detail) == (
        Stop.BUDGET_EXHAUSTED,
        "tool_calls",
    )
    assert len(bench.toolbox.evidence) == 2  # None of the 60 was run.


# Refused answers


def test_an_answer_without_the_groundwork_is_refused() -> None:
    bench = Bench([ask(submit()), *WORK, ask(submit())])
    assert bench.result.verification is Verification.VERIFIED
    refused = tool_results(requests_of(bench.gateway)[1])[-1]
    assert refused["accepted"] is False
    assert len(refused["reasons"]) == 3
    # This isn't a failed verification, so the one retry is still there.
    assert bench.result.reasons == ()


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (
            submit(propagation=[edge("inventory", "checkout", "ev_077")]),
            "ev_077 doesn't exist",
        ),
        (
            submit(
                propagation=[edge("gateway", "checkout"), edge("checkout", "inventory")]
            ),
            "no path leads from it to gateway",
        ),
    ],
)
def test_one_retry_after_a_failed_verification(bad: Any, reason: str) -> None:  # noqa: ANN401
    bench = Bench([*WORK, ask(bad), ask(submit())])
    assert reason in bench.last_words
    assert bench.result.verification is Verification.VERIFIED
    bench = Bench([*WORK, ask(bad)])
    result = bench.result
    assert result.stop is Stop.ANSWERED
    assert result.verification is Verification.FAILED
    assert result.verification.value == "low confidence, not verified"
    assert any(reason in text for text in result.reasons)
    assert result.second_read is SecondRead.NOT_DONE
    # It shows in the answer itself too, so nobody can miss it.
    assert result.diagnosis is not None
    assert all(cause.confidence <= 0.3 for cause in result.diagnosis.root_causes)
    assert "Low confidence, not verified" in result.diagnosis.unknowns[-1]


def test_a_cause_that_starts_after_its_effect_fails() -> None:
    builder = incident_with_late_inventory()
    bench = Bench([*WORK, ask(submit())], builder=builder)
    assert bench.result.verification is Verification.FAILED
    assert any("after checkout" in reason for reason in bench.result.reasons)


def incident_with_late_inventory() -> BundleBuilder:
    metrics = [
        *series("inventory", "latency_p95_ms", step(steady(20), steady(900), 390)),
        *series("checkout", "latency_p95_ms", step(steady(60, 3), steady(950))),
        *series("gateway", "latency_p95_ms", step(steady(100, 10), steady(990))),
    ]
    return BundleBuilder(services=SERVICES, metrics=metrics)


def test_an_answer_that_is_no_diagnosis_can_be_corrected() -> None:
    broken = submit(verdict="maybe")
    bench = Bench([*WORK, ask(broken), ask(broken), ask(submit())])
    assert "verdict" in bench.last_words
    assert bench.result.verification is Verification.VERIFIED


def test_calls_after_an_accepted_answer_are_not_run() -> None:
    bench = Bench([*WORK, ask(submit(), NORMAL)])
    assert bench.result.stop is Stop.ANSWERED
    assert len(bench.toolbox.evidence) == 4


# The second reader


def test_the_second_reader_sees_only_claims_and_evidence() -> None:
    bench = Bench([*WORK, ask(submit())])
    [request] = [r for r in requests_of(bench.gateway) if is_review(r)]
    assert [tool.name for tool in request.tools] == ["get_claims", "submit_review"]
    assert not any(isinstance(message, ModelTurn) for message in request.messages)
    [shown] = tool_results(request)
    assert [item["evidence_id"] for item in shown["evidence"]] == ["ev_003", "ev_004"]
    assert shown["evidence"][1]["tool"] == "query_metric"
    assert shown["evidence"][1]["result"]["status"] == "anomaly"


def test_the_second_reader_lowers_or_refutes() -> None:
    result = Bench([*WORK, ask(submit())], [review("weakened", 0.4)]).result
    assert result.diagnosis is not None
    assert result.diagnosis.root_causes[0].confidence == 0.4
    result = Bench([*WORK, ask(submit())], [review("refuted")]).result
    assert result.stop is Stop.ANSWERED
    assert result.diagnosis is not None
    assert result.diagnosis.verdict is Verdict.INSUFFICIENT_EVIDENCE


@pytest.mark.parametrize(
    "bad",
    [
        answer("I agree."),
        answer(ending=Ending.CUT_OFF),
        ask(("submit_review", {"judgement": "fine"})),
        ask(("get_claims", {})),
    ],
)
def test_the_spare_turn_is_for_an_unusable_review(bad: Turn) -> None:
    result = Bench([*WORK, ask(submit())], [bad, review("weakened", 0.1)]).result
    assert result.second_read is SecondRead.DONE
    assert result.spent.turns == 5
    result = Bench([*WORK, ask(submit())], [bad]).result
    assert result.second_read is SecondRead.UNAVAILABLE
    assert result.diagnosis is not None
    assert result.diagnosis.root_causes[0].confidence == 0.8


def test_a_refused_review_is_unavailable() -> None:
    result = Bench([*WORK, ask(submit())], [answer(ending=Ending.REFUSAL)]).result
    assert result.stop is Stop.ANSWERED
    assert result.second_read is SecondRead.UNAVAILABLE
    assert result.spent.turns == 4


# The conversation


def test_the_opening() -> None:
    first = requests_of(Bench([*WORK, ask(submit())]).gateway)[0]
    assert first.system == load_prompt("nightshift")
    assert first.messages[0] == UserText(text=load_prompt("start"))
    [triage] = tool_results(first)
    assert triage["alert_context"]["evidence_id"] == "ev_001"
    assert triage["service_graph"]["evidence_id"] == "ev_002"
    assert triage["hint"]["label"] == "statistical hint, often wrong"
    assert triage["hint"]["ranking"]


def test_without_the_hint() -> None:
    method = replace(NIGHTSHIFT, name="no-hint", opening=triage_opening(hint=False))
    first = requests_of(Bench([ask(MEASURE)], method=method).gateway)[0]
    [triage] = tool_results(first)
    assert triage.keys() == {"alert_context", "service_graph"}
    assert "statistical hint, often wrong" not in first.model_dump_json()


def test_without_the_checks() -> None:
    method = replace(NIGHTSHIFT, name="no-check", checks=False)
    bad = submit(propagation=[edge("inventory", "checkout", "ev_077")])
    bench = Bench([ask(bad), *WORK, ask(bad)], method=method)
    assert bench.result.stop is Stop.ANSWERED
    assert bench.result.verification is Verification.NOT_CHECKED
    assert bench.result.second_read is SecondRead.NOT_DONE
    # The ledger isn't part of that switch.
    assert "accepted" in tool_results(requests_of(bench.gateway)[1])[-1]


def test_the_conversation_only_grows() -> None:
    turns: list[Turn] = [
        answer("Hm."), answer(ending=Ending.CUT_OFF), answer(ending=Ending.UNUSABLE),
        ask(LEDGER), ask(CHANGES, MEASURE), ask(("nonsense", {})), ask(submit()),
    ]  # fmt: skip
    bench = Bench(turns, in_order=True, limits=Limits(turns=8))
    assert bench.result.stop is Stop.ANSWERED
    mine = [r for r in requests_of(bench.gateway) if not is_review(r)]
    for earlier, later in zip(mine, mine[1:], strict=False):
        assert later.messages[: len(earlier.messages)] == earlier.messages
        assert (later.system, later.tools) == (earlier.system, earlier.tools)
        assert len(later.messages) > len(earlier.messages)


def test_all_results_of_a_turn_are_in_one_message() -> None:
    bench = Bench([ask(LEDGER), ask(CHANGES, MEASURE, NORMAL), ask(submit())])
    last = requests_of(bench.gateway)[2].messages[-1]
    assert last.kind == "results"
    assert [result.name for result in last.results] == [
        "list_changes", "query_metric", "query_metric",
    ]  # fmt: skip


def test_an_answer_without_a_tool_is_asked_to_go_on() -> None:
    bench = Bench([answer("I think it is inventory."), *WORK, ask(submit())])
    messages = requests_of(bench.gateway)[1].messages
    assert messages[-2].kind == "model"
    assert messages[-1] == UserText(text=load_prompt("continue"))


@pytest.mark.parametrize("ending", [Ending.CUT_OFF, Ending.UNUSABLE])
def test_an_unusable_reply_is_dropped(ending: Ending) -> None:
    bench = Bench(
        [answer("half a", ending=ending), *WORK, ask(submit())], in_order=True
    )
    messages = requests_of(bench.gateway)[1].messages
    assert messages[-1] == Notice(text=load_prompt("repeat"))
    assert "half a" not in bench.last_words
    assert bench.result.stop is Stop.ANSWERED


def test_a_wrong_call_gets_a_short_error() -> None:
    bad = ask(("get_trace", {}), ("nonsense", {}), ("update_ledger", {"x": 1}))
    bench = Bench([bad, *WORK, ask(submit())])
    results = [
        r
        for m in requests_of(bench.gateway)[1].messages
        if m.kind == "results"
        for r in m.results
    ][1:]
    assert [result.is_error for result in results] == [True, True, True]
    assert "tool: unknown" in results[1].content
    assert bench.result.stop is Stop.ANSWERED


def test_triage_can_be_asked_for_again() -> None:
    bench = Bench([ask(("get_triage", {})), *WORK, ask(submit())])
    first, again = tool_results(requests_of(bench.gateway)[1])
    assert first == again


# Limits


def test_at_80_percent_the_agent_is_told_once_to_finish() -> None:
    finish = Notice(text=load_prompt("finish"))
    bench = Bench([ask(MEASURE)])
    asked = [list(r.messages).count(finish) for r in requests_of(bench.gateway)]
    # 80% of 18 turns is reached after 15 of them.
    assert asked == [0] * 15 + [1] * 3


def test_time_runs_out() -> None:
    bench = Bench([failed(after=100.0)], limits=Limits(wall_seconds=250))
    assert bench.result.stop is Stop.PROVIDER_ERROR

    slow = Slow()
    result = investigate(
        NIGHTSHIFT, fake_gateway(slow), new_toolbox(), MemoryStore(), "run-1",
        clock=lambda: slow.now,
    )  # fmt: skip
    assert (result.stop, result.detail) == (Stop.BUDGET_EXHAUSTED, "wall_seconds")
    assert result.spent.seconds >= 270


class Slow(Script):
    """Each answer takes 40 seconds."""

    def __init__(self) -> None:
        super().__init__([ask(MEASURE)])
        self.now = 0.0

    def __call__(self, request: Any) -> Any:  # noqa: ANN401
        self.now += 40
        return super().__call__(request)


def test_a_provider_that_reports_too_much_ends_the_run() -> None:
    bench = Bench([ask(MEASURE, input=600_000)])
    assert (bench.result.stop, bench.result.detail) == (
        Stop.BUDGET_EXHAUSTED,
        "input_tokens",
    )


# One call only


def test_a_method_with_one_call() -> None:
    method = replace(NIGHTSHIFT, name="one", one_call=True, ledger=False, checks=False)
    good = Bench([ask(submit())], method=method).result
    assert (good.stop, good.spent.turns) == (Stop.ANSWERED, 1)
    assert good.diagnosis is not None
    for turn, text in (
        (answer("It is inventory."), "It is inventory."),
        (ask(submit(verdict="maybe")), '"maybe"'),
        (ask(MEASURE), ""),
        (answer("half", ending=Ending.CUT_OFF), "half"),
    ):
        bad = Bench([turn], method=method).result
        assert (bad.stop, bad.spent.turns) == (Stop.ANSWERED, 1)
        assert bad.diagnosis is None
        assert text in (bad.raw_output or "")


# Starting again


def test_a_finished_run_costs_nothing_more() -> None:
    bench = Bench([*WORK, ask(submit())])
    again = fake_gateway(Script([]))
    result = investigate(
        NIGHTSHIFT, again, new_toolbox(), bench.store, "run-1", clock=lambda: 0.0
    )
    assert result == bench.result
    assert requests_of(again) == []


def test_another_setup_cannot_continue_a_run() -> None:
    bench = Bench([*WORK, ask(submit())])
    other = replace(NIGHTSHIFT, system="Something else.")
    for method, toolbox, limits in (
        (other, new_toolbox(), Limits()),
        (NIGHTSHIFT, new_toolbox(incident_with_late_inventory()), Limits()),
        (NIGHTSHIFT, new_toolbox(), Limits(turns=3)),
    ):
        with pytest.raises(StoreError, match="another setup"):
            investigate(
                method, bench.gateway, toolbox, bench.store, "run-1", limits=limits
            )


def test_the_prompt_hash_covers_everything_the_model_is_told() -> None:
    assert len(NIGHTSHIFT.prompt_sha256) == 64
    hashes = {
        method.prompt_sha256
        for method in (
            NIGHTSHIFT,
            replace(NIGHTSHIFT, system="x"),
            replace(NIGHTSHIFT, start="x"),
            replace(NIGHTSHIFT, checks=False),
        )
    }
    assert len(hashes) == 4


def test_saved_steps_are_plain_json() -> None:
    bench = Bench([*WORK, ask(submit())])
    kinds = [record.step.kind for record in bench.store.load("run-1")]
    assert kinds == [
        "started",
        "call_opened", "call_done", "tool_done",
        "call_opened", "call_done", "tool_done", "tool_done",
        "call_opened", "call_done", "checked", "tool_done",
        "call_opened", "call_done", "tool_done",
        "ended",
    ]  # fmt: skip
    for record in bench.store.load("run-1"):
        json.loads(record.model_dump_json())
    assert "latency_p95_ms" in bench.store.load("run-1")[7].model_dump_json()
