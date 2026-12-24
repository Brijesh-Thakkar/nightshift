"""The only door to the tools: checks arguments, keeps evidence, limits results.

AIOpsLab (https://arxiv.org/abs/2501.06706) saw agents repeat the same call, so an
identical one isn't run again (AGT-04). OpenRCA 2.0 (https://arxiv.org/abs/2606.27154)
saw claims without evidence, so every result has an ID, and its stored query can be run
again and compared (PRD section 6.1, step 4).
"""

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError

from nightshift_core.model import EvidenceId, Sha256, StrictModel
from nightshift_telemetry.answer import Answer, Status, compact, render
from nightshift_telemetry.backend import TelemetryBackend
from nightshift_telemetry.bundle import open_bundle
from nightshift_telemetry.safe import SafeTelemetry
from nightshift_telemetry.signals import observe
from nightshift_telemetry.tools import (
    logs,
    metrics,
    overview,
    resources,
    runbooks,
    traces,
)
from nightshift_telemetry.tools.incident import ArgumentError, Incident, NoArguments
from nightshift_telemetry.triage import Observed, Triage, triage

MAX_ARGUMENTS = 4096  # Characters of JSON.
MAX_PROBLEMS = 3


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[StrictModel]
    run: Callable[[Incident, Any], Answer]


TOOLS = {
    "get_alert_context": Tool(
        "The alert, objectives, time window and recorded metrics.",
        NoArguments,
        overview.get_alert_context,
    ),
    "get_service_graph": Tool(
        "Services, their dependencies, and call and error rates.",
        NoArguments,
        overview.get_service_graph,
    ),
    "list_changes": Tool(
        "Deploys, setting changes and flag changes in a window.",
        overview.ListChanges,
        overview.list_changes,
    ),
    "get_change_diff": Tool(
        "The settings that one change touched, before and after.",
        overview.GetChangeDiff,
        overview.get_change_diff,
    ),
    "query_metric": Tool(
        "One metric of one service: normal value, value in the window, onset.",
        metrics.QueryMetric,
        metrics.query_metric,
    ),
    "compare_services": Tool(
        "One metric across all services, ranked by how far it moved.",
        metrics.CompareServices,
        metrics.compare_services,
    ),
    "search_logs": Tool(
        "Kinds of log message with counts, new and rising ones first.",
        logs.SearchLogs,
        logs.search_logs,
    ),
    "get_log_examples": Tool(
        "Up to five sanitized examples of one log message.",
        logs.GetLogExamples,
        logs.get_log_examples,
    ),
    "find_traces": Tool(
        "Slow or failed traces of a service.",
        traces.FindTraces,
        traces.find_traces,
    ),
    "get_trace": Tool(
        "The spans of one trace, with the critical path.",
        traces.GetTrace,
        traces.get_trace,
    ),
    "get_workload_state": Tool(
        "Pod states, restarts and events of a service.",
        resources.GetWorkloadState,
        resources.get_workload_state,
    ),
    "get_db_health": Tool(
        "Connection pools and the time of database commands.",
        resources.GetDbHealth,
        resources.get_db_health,
    ),
    "search_runbooks": Tool(
        "Reviewed advice on how to check something.",
        runbooks.SearchRunbooks,
        runbooks.search_runbooks,
    ),
}


class Evidence(StrictModel):
    """A stored query and the hash of its whole answer. `arguments` is JSON."""

    evidence_id: EvidenceId
    tool: str
    arguments: Annotated[str, Field(max_length=MAX_ARGUMENTS)]
    status: Status
    sha256: Sha256


class ToolResult(StrictModel):
    """`content` is the text for the model. An error has no evidence ID."""

    content: str
    evidence_id: EvidenceId | None = None
    status: Status | None = None
    cut: bool = False
    repeated: bool = False

    @property
    def is_error(self) -> bool:
        return self.evidence_id is None


class Toolbox:
    def __init__(self, backend: TelemetryBackend) -> None:
        self._incident = Incident(SafeTelemetry(backend))
        self._calls: dict[tuple[str, str], Evidence] = {}

    @property
    def evidence(self) -> tuple[Evidence, ...]:
        return tuple(self._calls.values())

    def triage(self) -> Triage:
        return triage(self._incident.telemetry)

    def observe(self) -> Observed:
        """Say which components were abnormal, for code that checks a diagnosis."""
        return observe(self._incident)

    def restore(self, evidence: Evidence) -> None:
        """Put back a call from before a restart, so that it isn't run again."""
        if evidence.evidence_id != self._next_id():
            raise ValueError(f"{evidence.evidence_id} is not the next evidence ID")
        self._calls[evidence.tool, evidence.arguments] = evidence

    def _next_id(self) -> str:
        return f"ev_{len(self._calls) + 1:03}"

    def call(self, tool: str, arguments: Mapping[str, object]) -> ToolResult:
        """Run a tool. A wrong call gives a short error that lists what is valid."""
        try:
            parsed = _parse(tool, arguments)
            stored = json.dumps(parsed.model_dump(mode="json"), sort_keys=True)
            earlier = self._calls.get((tool, stored))
            if earlier is not None:
                return _repeated(earlier)
            answer = TOOLS[tool].run(self._incident, parsed)
        except ArgumentError as error:
            return ToolResult(content=compact({"error": str(error)}))
        evidence = Evidence(
            evidence_id=self._next_id(),
            tool=tool,
            arguments=stored,
            status=answer.status,
            sha256=answer.sha256(),
        )
        self._calls[tool, stored] = evidence
        content, cut = render(evidence.evidence_id, answer)
        return ToolResult(
            content=content,
            evidence_id=evidence.evidence_id,
            status=answer.status,
            cut=cut,
        )

    def confirms(self, evidence: Evidence) -> bool:
        """Run a stored query again and compare the whole answer."""
        try:
            parsed = _parse(evidence.tool, json.loads(evidence.arguments))
            answer = TOOLS[evidence.tool].run(self._incident, parsed)
        except ArgumentError, ValueError:
            return False
        same = answer.sha256() == evidence.sha256
        return same and answer.status is evidence.status


@contextmanager
def open_replay(folder: Path) -> Iterator[Toolbox]:
    """Open the tools on a recorded incident. Raises BundleError if it isn't valid."""
    with open_bundle(folder) as bundle:
        yield Toolbox(bundle)


def _parse(tool: str, arguments: Mapping[str, object]) -> StrictModel:
    if tool not in TOOLS:
        raise ArgumentError(f"tool: unknown. Valid: {', '.join(TOOLS)}")
    model = TOOLS[tool].arguments
    try:
        text = json.dumps(arguments, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise ArgumentError("arguments: must be a JSON object") from error
    if len(text) > MAX_ARGUMENTS:
        raise ArgumentError(f"arguments: at most {MAX_ARGUMENTS} characters")
    try:
        return model.model_validate_json(text)
    except ValidationError as error:
        problems = error.errors(include_url=False, include_input=False)
        shown = "; ".join(_describe(model, p) for p in problems[:MAX_PROBLEMS])
        raise ArgumentError(shown) from None


def _describe(model: type[StrictModel], problem: Mapping[str, Any]) -> str:
    """Name the argument and what is allowed, and never repeat what was sent."""
    if problem["type"] == "extra_forbidden":
        valid = ", ".join(model.model_fields) or "none"
        return f"unknown argument. Valid: {valid}"
    place = ".".join(str(part) for part in problem["loc"]) or "arguments"
    return f"{place}: {problem['msg']}"


def _repeated(evidence: Evidence) -> ToolResult:
    note = f"The same call gave {evidence.evidence_id} before. It wasn't run again."
    return ToolResult(
        content=compact(
            {
                "evidence_id": evidence.evidence_id,
                "status": evidence.status,
                "note": note,
            }
        ),
        evidence_id=evidence.evidence_id,
        status=evidence.status,
        repeated=True,
    )
