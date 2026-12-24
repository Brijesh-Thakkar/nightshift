"""The investigation: ask the model, run its tools, and check its answer (PRD 6.1).

Everything that can't be repeated goes through the journal: calls to the model, tools,
checks and waits. The rest follows from those, so a run that starts again after a crash
rebuilds the same conversation (AGT-10).

The conversation only grows. A reply that was cut off or malformed is left out of it and
followed by a notice, because a provider can refuse a history that was edited.
"""

import hashlib
import json
import time
from collections.abc import Callable
from functools import partial
from typing import Any

from nightshift_agent.budget import (
    NOTHING,
    Budget,
    BudgetExhausted,
    Keep,
    Limit,
    Limits,
    Reservation,
    Role,
)
from nightshift_agent.gateway.estimate import Measured, prompt_tokens
from nightshift_agent.gateway.gateway import CallRecord, Gateway
from nightshift_agent.gateway.messages import (
    CallResult,
    Ending,
    HarnessCall,
    Message,
    ModelTurn,
    Notice,
    Reply,
    Request,
    Results,
    ToolCall,
    ToolSpec,
    UserText,
)
from nightshift_agent.ledger import UPDATE, Ledger, missing_steps, read_update
from nightshift_agent.method import (
    CONTINUE,
    FINISH,
    READER,
    READER_START,
    REPEAT,
    Method,
)
from nightshift_agent.pace import NoRequestsLeft, Pace, no_wait
from nightshift_agent.reader import (
    CLAIMS,
    REVIEW,
    Review,
    add_unknown,
    apply_review,
    claims_and_evidence,
    read_review,
)
from nightshift_agent.steps import (
    CallDone,
    CallLost,
    CallOpened,
    Checked,
    Ended,
    RunResult,
    SecondRead,
    Spent,
    Started,
    Stop,
    ToolDone,
    Verification,
    Waited,
)
from nightshift_agent.store import Journal, RunStore, StoreError
from nightshift_agent.submission import SUBMIT, read_diagnosis
from nightshift_agent.tools import InvalidArguments
from nightshift_agent.verifier import verify
from nightshift_core.diagnosis import Diagnosis, Verdict
from nightshift_telemetry.answer import compact
from nightshift_telemetry.toolbox import Toolbox

MAX_FAILURES = 3  # Of one request. Then the run ends as provider_error (AGT-12).
BACKOFF = (2.0, 8.0)  # Seconds before the second and the third try.
UNVERIFIED_CONFIDENCE = 0.3
# What the investigation leaves over for the second reader. claims_and_evidence stops
# well below this many tokens.
FOR_THE_READER = Keep(input_tokens=30_000, output_tokens=2_000, seconds=30)


class _Refused(Exception):
    pass


class _Outage(Exception):
    pass


def investigate(
    method: Method,
    gateway: Gateway,
    toolbox: Toolbox,
    store: RunStore,
    run_id: str,
    *,
    limits: Limits | None = None,
    pace: Pace = no_wait,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> RunResult:
    """Run an investigation, or continue the one with this ID.

    `toolbox` must be new. Its earlier calls are restored from the saved steps.
    `pace` spaces out the requests, which counts as working time.
    """
    journal = Journal(store, run_id, clock)
    run = _Investigation(
        method, gateway, toolbox, journal, limits or Limits(), pace, sleep
    )
    return run.run()


class _Investigation:
    def __init__(
        self,
        method: Method,
        gateway: Gateway,
        toolbox: Toolbox,
        journal: Journal,
        limits: Limits,
        pace: Pace,
        sleep: Callable[[float], None],
    ) -> None:
        self.method = method
        self.gateway = gateway
        self.toolbox = toolbox
        self.journal = journal
        self.budget = Budget(limits, gateway.price)
        self.pace = pace
        self.sleep = sleep
        self.observed = toolbox.observe()
        self.ledger = Ledger()
        self.messages: list[Message] = [UserText(text=method.start)]
        self.measured: Measured | None = None
        self.opening: str | None = None
        self.results: dict[str, dict[str, Any]] = {}  # By evidence ID.
        self.records: list[CallRecord] = []
        self.verification = Verification.NOT_CHECKED
        self.reasons: tuple[str, ...] = ()
        self.second_read = SecondRead.NOT_DONE

    def run(self) -> RunResult:
        diagnosis: Diagnosis | None = None
        raw: str | None = None
        detail = ""
        try:
            self._start()
            if self.method.one_call:
                diagnosis, raw = self._one_call()
            else:
                diagnosis = self._investigate()
            if self.verification is Verification.VERIFIED:
                diagnosis = self._read_again(diagnosis)
            stop = Stop.ANSWERED
        except _Refused as error:
            stop, detail = Stop.REFUSAL, str(error)
        except _Outage as error:
            stop, detail = Stop.PROVIDER_ERROR, str(error)
        except BudgetExhausted as error:
            stop, detail = Stop.BUDGET_EXHAUSTED, error.limit.value
        if stop is not Stop.ANSWERED:
            diagnosis = raw = None
            self.verification = Verification.NOT_CHECKED  # There is no answer.
        if diagnosis is not None:
            raw = diagnosis.model_dump_json(by_alias=True)
        result = self._result(stop, detail, diagnosis, raw)
        return self.journal.step(Ended, lambda: Ended(result=result)).result

    def _start(self) -> None:
        setup = self._setup_sha256()

        def do() -> Started:
            opening = self.method.opening
            content = opening.build(self.toolbox) if opening else None
            return Started(
                setup_sha256=setup, opening=content, evidence=self.toolbox.evidence
            )

        started = self.journal.step(Started, do)
        if started.setup_sha256 != setup:
            raise StoreError("the run was started with another setup or incident")
        for evidence in started.evidence[len(self.toolbox.evidence) :]:
            self.toolbox.restore(evidence)
        self.budget.reserve_tools(len(started.evidence))
        if self.method.opening is not None and started.opening is not None:
            self.opening = started.opening
            for part in json.loads(started.opening).values():
                self._remember(part)
            self.messages += _called(self.method.opening.spec, started.opening)

    def _setup_sha256(self) -> str:
        """Two processes may only work on one run if all of this is the same."""
        setup = [
            self.method.name,
            self.method.prompt_sha256,
            self.gateway.model,
            self.gateway.effort,
            self.budget.limits.model_dump(),
            self.observed.model_dump(mode="json"),
        ]
        return hashlib.sha256(json.dumps(setup).encode()).hexdigest()

    # The conversation

    def _investigate(self) -> Diagnosis:
        told = False
        while True:
            if not told and self.budget.near():
                self.messages.append(Notice(text=FINISH))
                told = True
            reply = self._ask_next()
            if reply.ending is Ending.REFUSAL:
                raise _Refused(reply.reason)
            if reply.ending in (Ending.CUT_OFF, Ending.UNUSABLE) or not reply.blocks:
                self.messages.append(Notice(text=REPEAT))
                continue
            self.messages.append(ModelTurn(blocks=reply.blocks))
            if reply.ending is Ending.ANSWER:
                self.messages.append(UserText(text=CONTINUE))
                continue
            self.budget.reserve_tools(len(reply.calls))
            results = []
            for call in reply.calls:
                result, diagnosis = self._run_tool(call)
                if diagnosis is not None:
                    return diagnosis
                results.append(result)
            self.messages.append(Results(results=tuple(results)))

    def _one_call(self) -> tuple[Diagnosis | None, str]:
        """Take what the first reply says. There is no second chance."""
        reply = self._ask_next()
        if reply.ending is Ending.REFUSAL:
            raise _Refused(reply.reason)
        for call in reply.calls:
            if call.name == SUBMIT.name:
                try:
                    return read_diagnosis(call.arguments), ""
                except InvalidArguments:
                    return None, json.dumps(call.arguments)
        return None, reply.text

    def _ask_next(self) -> Reply:
        sent = len(self.messages)
        reply = self._ask(
            Role.INVESTIGATE,
            self.method.system,
            self.method.tools,
            tuple(self.messages),
            self.measured,
        )
        # What was just measured. The reply itself comes back in the next prompt,
        # unless it is dropped. Counting it in both cases is only more careful.
        tokens = reply.tokens
        dropped = reply.ending in (Ending.CUT_OFF, Ending.UNUSABLE) or not reply.blocks
        self.measured = Measured(
            messages=sent if dropped else sent + 1,
            tokens=tokens.prompt + tokens.output,
        )
        return reply

    def _ask(
        self,
        role: Role,
        system: str,
        tools: tuple[ToolSpec, ...],
        messages: tuple[Message, ...],
        measured: Measured | None = None,
    ) -> Reply:
        """Make one call, with a few retries. Each try has its own reservation."""
        reads = role is Role.INVESTIGATE and self.method.checks
        keep = FOR_THE_READER if reads else NOTHING
        request = Request(
            model=self.gateway.model,
            effort=self.gateway.effort,
            max_output=1,  # Replaced by what the budget allows.
            system=system,
            tools=tools,
            messages=messages,
        )
        prompt = prompt_tokens(request, measured)
        failures, number, problem = 0, 0, ""
        while True:
            number += 1
            self.budget.advance(self.journal.elapsed)
            try:
                held = self.budget.reserve_call(role, prompt, keep)
                if not self.journal.replaying:
                    self._wait_for_turn(held, keep)
            except BudgetExhausted:
                if failures:  # The provider used it up, and not the agent.
                    raise _Outage(problem) from None
                raise
            replayed = self.journal.replaying
            opened = CallOpened(held=held, attempt=number)
            if self.journal.step(CallOpened, partial(_same, opened)) != opened:
                raise StoreError("the saved call doesn't fit. Continue isn't safe")
            if self.journal.next_is(CallLost) or (
                replayed and not self.journal.replaying
            ):
                self.journal.step(CallLost, CallLost)
                self.budget.forfeit(held)
                continue
            sent = request.model_copy(update={"max_output": held.output_tokens})
            seconds = self.budget.seconds_left(keep)
            attempt = self.journal.step(
                CallDone,
                partial(self._call, sent, held, number, seconds),
            ).attempt
            self.records.append(attempt.record)
            if attempt.reply is not None:
                self.budget.settle(held, attempt.reply.tokens)
                return attempt.reply
            if attempt.maybe_charged:
                self.budget.forfeit(held)
            else:
                self.budget.release(held)
            failures += 1
            problem = attempt.record.reason
            if not attempt.retry or failures >= MAX_FAILURES:
                raise _Outage(problem)
            wait = max(BACKOFF[failures - 1], attempt.after or 0.0)
            self.budget.advance(self.journal.elapsed)
            if wait >= self.budget.seconds_left(keep):
                raise _Outage(problem)
            self.journal.step(Waited, partial(self._wait, wait))

    def _wait_for_turn(self, held: Reservation, keep: Keep) -> None:
        """Nothing is saved: after a crash, the request gets a new turn."""
        try:
            wait = self.pace(held.input_tokens)
        except NoRequestsLeft:
            self.budget.release(held)
            raise BudgetExhausted(Limit.REQUESTS) from None
        self.budget.advance(self.journal.now)
        if wait >= self.budget.seconds_left(keep):
            self.budget.release(held)
            raise BudgetExhausted(Limit.WALL_SECONDS)
        if wait > 0:
            self.sleep(wait)
            self.budget.advance(self.journal.now)

    def _call(
        self, request: Request, held: Reservation, number: int, seconds: float
    ) -> CallDone:
        return CallDone(attempt=self.gateway.attempt(request, held, number, seconds))

    def _wait(self, seconds: float) -> Waited:
        self.sleep(seconds)
        return Waited(seconds=seconds)

    # Tools

    def _run_tool(self, call: ToolCall) -> tuple[CallResult, Diagnosis | None]:
        """Return the result, and the diagnosis if this call gave the final answer."""
        diagnosis = None
        if call.name == SUBMIT.name:
            text, is_error, diagnosis = self._submit(call)
        elif self.method.ledger and call.name == UPDATE.name:
            text, is_error = self._update_ledger(call)
        elif self.method.opening is not None and call.name == self.method.opening.name:
            text, is_error = self.opening or "", False
        else:
            return self._query(call), None
        result = _answer(call, text, is_error=is_error)
        done = self.journal.step(ToolDone, lambda: ToolDone(result=result))
        return done.result, diagnosis

    def _query(self, call: ToolCall) -> CallResult:
        def do() -> ToolDone:
            if call.arguments is None:
                text = compact({"error": "arguments: must be a JSON object"})
                return ToolDone(result=_answer(call, text, is_error=True))
            before = len(self.toolbox.evidence)
            found = self.toolbox.call(call.name, call.arguments)
            new = self.toolbox.evidence[before:]
            return ToolDone(
                result=_answer(call, found.content, is_error=found.is_error),
                evidence=new[0] if new else None,
            )

        replayed = self.journal.replaying
        done = self.journal.step(ToolDone, do)
        if done.evidence is not None:
            if replayed:
                self.toolbox.restore(done.evidence)
            self._remember(json.loads(done.result.content))
        return done.result

    def _remember(self, result: object) -> None:
        """Keep a result as the agent saw it, for the second reader."""
        if isinstance(result, dict) and "evidence_id" in result:
            query = next(
                item
                for item in self.toolbox.evidence
                if item.evidence_id == result["evidence_id"]
            )
            self.results[query.evidence_id] = {
                "tool": query.tool,
                "arguments": json.loads(query.arguments),
                "result": result,
            }

    def _update_ledger(self, call: ToolCall) -> tuple[str, bool]:
        evidence = self.toolbox.evidence
        try:
            self.ledger.update(read_update(call.arguments), evidence)
        except InvalidArguments as error:
            return compact({"error": str(error)}), True
        favourite = self.ledger.favourite
        missing = missing_steps(self.ledger, evidence, self.observed)
        text = compact(
            {
                "hypotheses": len(self.ledger.hypotheses),
                "favourite": favourite.id if favourite else None,
                "missing_before_you_can_submit": missing,
            }
        )
        return text, False

    # The answer

    def _submit(self, call: ToolCall) -> tuple[str, bool, Diagnosis | None]:
        try:
            diagnosis = read_diagnosis(call.arguments)
        except InvalidArguments as error:
            return _not_accepted("It isn't a valid diagnosis.", (str(error),))
        if self.method.ledger:
            missing = missing_steps(
                self.ledger, self.toolbox.evidence, self.observed, diagnosis
            )
            if missing:
                return _not_accepted("Something is still missing.", missing)
        accepted = compact({"accepted": True})
        if not self.method.checks:
            return accepted, False, diagnosis
        found = self.journal.step(
            Checked, lambda: Checked(reasons=verify(diagnosis, self.toolbox))
        ).reasons
        if not found:
            self.verification, self.reasons = Verification.VERIFIED, ()
            return accepted, False, diagnosis
        if not self.reasons:
            self.reasons = found
            return _not_accepted(
                "The telemetry doesn't support it. You have one more try.", found
            )
        self.verification, self.reasons = Verification.FAILED, found
        return accepted, False, _unverified(diagnosis, found)

    def _read_again(self, diagnosis: Diagnosis | None) -> Diagnosis | None:
        """Let a fresh context look for what is wrong. It has one spare turn."""
        nothing_claimed = Verdict.INSUFFICIENT_EVIDENCE
        if diagnosis is None or diagnosis.verdict is nothing_claimed:
            return diagnosis
        claims = claims_and_evidence(diagnosis, self.results)
        messages: list[Message] = [
            UserText(text=READER_START),
            *_called(CLAIMS, claims),
        ]
        self.second_read = SecondRead.UNAVAILABLE
        for _ in range(
            self.budget.limits.reader_turns + self.budget.limits.spare_turns
        ):
            reply = self._ask(
                Role.SECOND_READ, READER, (CLAIMS, REVIEW), tuple(messages)
            )
            if reply.ending is Ending.REFUSAL:
                return diagnosis
            review = self._review(reply)
            if review is not None:
                self.second_read = SecondRead.DONE
                return apply_review(diagnosis, review)
            messages.append(Notice(text=REPEAT))
        return diagnosis

    def _review(self, reply: Reply) -> Review | None:
        for call in reply.calls:
            if call.name != REVIEW.name:
                continue
            self.budget.reserve_tools(1)
            try:
                review = read_review(call.arguments)
            except InvalidArguments:
                return None
            result = _answer(call, compact({"accepted": True}), is_error=False)
            self.journal.step(ToolDone, partial(ToolDone, result=result))
            return review
        return None

    def _result(
        self, stop: Stop, detail: str, diagnosis: Diagnosis | None, raw: str | None
    ) -> RunResult:
        budget = self.budget
        return RunResult(
            stop=stop,
            detail=detail,
            diagnosis=diagnosis,
            raw_output=raw,
            verification=self.verification,
            reasons=self.reasons,
            second_read=self.second_read,
            spent=Spent(
                input_tokens=budget.input_tokens,
                output_tokens=budget.output_tokens,
                turns=budget.turns,
                tool_calls=budget.tool_calls,
                seconds=self.journal.elapsed,
                cost_nano=budget.committed_cost_nano,
            ),
            calls=tuple(self.records),
        )


def _same(opened: CallOpened) -> CallOpened:
    return opened


def _called(tool: ToolSpec, content: str) -> tuple[Message, Message]:
    """Show a result that our own code asked for, as if the model had."""
    call_id = f"opening_{tool.name}"
    result = CallResult(call_id=call_id, name=tool.name, content=content)
    return HarnessCall(call_id=call_id, name=tool.name), Results(results=(result,))


def _answer(call: ToolCall, text: str, *, is_error: bool) -> CallResult:
    return CallResult(
        call_id=call.call_id, name=call.name, content=text, is_error=is_error
    )


def _not_accepted(
    problem: str, reasons: tuple[str, ...]
) -> tuple[str, bool, Diagnosis | None]:
    text = compact({"accepted": False, "problem": problem, "reasons": reasons})
    return text, True, None


def _unverified(diagnosis: Diagnosis, reasons: tuple[str, ...]) -> Diagnosis:
    """Mark the answer itself, so the failure shows wherever it is shown."""
    causes = tuple(
        cause.model_copy(
            update={"confidence": min(cause.confidence, UNVERIFIED_CONFIDENCE)}
        )
        for cause in diagnosis.root_causes
    )
    text = f"Low confidence, not verified: {' '.join(reasons)}"
    return diagnosis.model_copy(
        update={"root_causes": causes, "unknowns": add_unknown(diagnosis, text)}
    )
