"""Check every claim of an answer against the telemetry, without an LLM.

OpenRCA 2.0 (https://arxiv.org/abs/2606.27154) found that naming the right service can
hide reasoning that nothing supports, so the path to it is checked too (PRD section 6.1,
step 4). `verify` returns a specific reason for each claim that fails. No reason means
that the answer passed.

For the verdict `fault`:

- Each cited result exists, and its query gives the same result again.
- Each cause cites a result, was abnormal, and began when the telemetry says so.
- Each step links two components that are known to be connected. A problem usually
  spreads from the called service to its caller, against the direction of the calls. A
  caller can also overload what it calls. So a step may go either way along a call.
- Both ends of a step were abnormal, and the first didn't start after the second. One
  scrape interval is allowed, because the samples aren't more exact than that.
- Each path starts at a cause and leads to the service that raised the alert. A step
  that leads anywhere else is refused, so a reversed path never passes.

For `no_fault`: a normal metric can't prove that all is well, and a busy hour moves many
metrics. So the answer must cite a normal result from the time of the problem, and
nothing may have failed: no failed call, no burst of errors, no trouble with a pod and
no silence.

For `insufficient_evidence`: it must say what is missing, and what it cites must exist.
It is never refused for being too careful, because it is the honest way out.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import chain

from nightshift_core.components import ComponentId
from nightshift_core.diagnosis import (
    Diagnosis,
    PropagationEdge,
    Relation,
    RootCause,
    Verdict,
)
from nightshift_telemetry.answer import Status
from nightshift_telemetry.toolbox import Evidence, Toolbox
from nightshift_telemetry.triage import Observed, Signal

STORES = {ComponentId.POSTGRES, ComponentId.REDIS}
# PRD section 5.1. A call that never arrived leaves no trace, so these need none.
KNOWN = {
    ComponentId.POSTGRES: {
        ComponentId.CATALOG,
        ComponentId.CHECKOUT,
        ComponentId.INVENTORY,
    },
    ComponentId.REDIS: {
        ComponentId.CATALOG,
        ComponentId.CART,
        ComponentId.CHECKOUT,
        ComponentId.NOTIFIER,
    },
    ComponentId.PAYMENT_PROVIDER: {ComponentId.PAYMENT},
}
# Signs that something failed. More load alone can move a metric or slow a call.
FAILURES = {Signal.FAILED_CALLS, Signal.ERROR_LOGS, Signal.POD_STATE, Signal.SILENCE}


def verify(diagnosis: Diagnosis, toolbox: Toolbox) -> tuple[str, ...]:
    """Return why the answer isn't supported, or nothing if it is."""
    observed = toolbox.observe()
    known = {item.evidence_id: item for item in toolbox.evidence}
    found = [*_evidence(diagnosis, toolbox, known)]
    match diagnosis.verdict:
        case Verdict.FAULT:
            for cause in diagnosis.root_causes:
                found += _cause(cause, observed)
            for edge in diagnosis.propagation:
                found += _edge(edge, observed)
            found += _path(diagnosis, observed.alert_service)
        case Verdict.NO_FAULT:
            found += _no_fault(diagnosis, known, observed)
        case Verdict.INSUFFICIENT_EVIDENCE:
            if not diagnosis.unknowns:
                found.append("Please say in unknowns what is missing.")
    return tuple(dict.fromkeys(found))


def cited(diagnosis: Diagnosis) -> tuple[str, ...]:
    """Every evidence ID in the answer, once, in the order of the answer."""
    found = [claim.evidence_ids for claim in diagnosis.root_causes]
    found += [claim.evidence_ids for claim in diagnosis.propagation]
    found += [claim.evidence_ids for claim in diagnosis.rejected_hypotheses]
    return tuple(dict.fromkeys(chain.from_iterable(found)))


def _evidence(
    diagnosis: Diagnosis, toolbox: Toolbox, known: dict[str, Evidence]
) -> Iterator[str]:
    for evidence_id in cited(diagnosis):
        if evidence_id not in known:
            yield f"{evidence_id} doesn't exist. Cite only IDs from your results."
        elif not toolbox.confirms(known[evidence_id]):
            yield f"{evidence_id} gave another result when its query was run again."


def _cause(cause: RootCause, observed: Observed) -> Iterator[str]:
    name = cause.component_id.value
    if not cause.evidence_ids:
        yield f"{name}: cite at least one result for this cause."
    since = observed.since(cause.component_id)
    if since is None:
        yield _normal(cause.component_id)
    claimed = cause.onset.timestamp()
    if claimed < observed.start:
        yield f"{name}: the claimed onset is before the recording."
    if since is not None and claimed > since + observed.interval:
        yield f"{name}: the claimed onset is after {_clock(since)}, when it began."


def _path(diagnosis: Diagnosis, alert: ComponentId) -> Iterator[str]:
    causes = [cause.component_id for cause in diagnosis.root_causes]
    for component in dict.fromkeys(
        [*causes, *(edge.target for edge in diagnosis.propagation)]
    ):
        if alert not in _reached(component, diagnosis):
            yield (
                f"{component}: no path leads from it to {alert}, which raised the"
                " alert."
            )
    explained = {found for cause in causes for found in _reached(cause, diagnosis)}
    for source in dict.fromkeys(edge.source for edge in diagnosis.propagation):
        if source not in explained:
            yield f"{source}: it is in the path, but no root cause leads to it."


def _edge(edge: PropagationEdge, observed: Observed) -> Iterator[str]:
    source, target, relation = edge.source, edge.target, edge.relation
    name = f"{source} to {target}"
    ends = {source, target}
    if relation in (Relation.RUNS_ON, Relation.CONFIGURED_BY):
        yield (
            f"{name}: {relation} can't link two components. Name the component that"
            " broke, and cite the change or the pod as evidence."
        )
        return
    if relation in (Relation.READS, Relation.WRITES) and not ends & STORES:
        yield f"{name}: {relation} needs postgres or redis at one end."
    if relation is Relation.CONSUMES and ComponentId.REDIS not in ends:
        yield f"{name}: consumes needs redis at one end, which holds the queue."
    if not _connected(source, target, observed):
        yield f"{name}: no call between them was seen."
    first, second = observed.since(source), observed.since(target)
    if first is None:
        yield _normal(source)
    if second is None:
        yield _normal(target)
    if first is None or second is None:
        return
    if first > second + observed.interval:
        yield (
            f"{name}: {source} became abnormal {first - second:.0f} s after {target},"
            " so it can't be the cause of it."
        )


def _connected(source: ComponentId, target: ComponentId, observed: Observed) -> bool:
    seen = {frozenset((edge.caller, edge.callee)) for edge in observed.edges}
    known = target in KNOWN.get(source, ()) or source in KNOWN.get(target, ())
    return known or frozenset((source, target)) in seen


def _reached(start: ComponentId, diagnosis: Diagnosis) -> list[ComponentId]:
    reached = [start]
    for component in reached:  # The list grows while it is read.
        reached += [
            edge.target
            for edge in diagnosis.propagation
            if edge.source is component and edge.target not in reached
        ]
    return reached


def _no_fault(
    diagnosis: Diagnosis, known: dict[str, Evidence], observed: Observed
) -> Iterator[str]:
    results = [known[i] for i in cited(diagnosis) if i in known]
    if not any(_was_normal(result, observed) for result in results):
        yield (
            "Please cite at least one result with the status no_anomaly from after the"
            " onset, in rejected_hypotheses."
        )
    failed: dict[ComponentId, list[str]] = {}
    for item in observed.abnormal:
        if item.signal in FAILURES:
            failed.setdefault(item.component, []).append(item.signal.value)
    if failed:
        text = ", ".join(f"{name} ({', '.join(s)})" for name, s in failed.items())
        yield f"It isn't true that nothing broke, because something failed: {text}"[
            :200
        ]


def _was_normal(result: Evidence, observed: Observed) -> bool:
    window = json.loads(result.arguments).get("window")
    if result.status is not Status.NO_ANOMALY or window is None:
        return False
    return datetime.fromisoformat(window["end"]).timestamp() > observed.onset


def _normal(component: ComponentId) -> str:
    return f"{component}: nothing abnormal was measured there."


def _clock(time: float) -> str:
    return datetime.fromtimestamp(time, UTC).strftime("%H:%M:%S")
