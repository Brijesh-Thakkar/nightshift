"""The service graph, as the traces show it (PRD section 6.1, step 1).

A call to another service shows as a span whose parent belongs to the caller. A call to
Postgres or Redis shows as a span named after the command. A call that never arrived
leaves no such trace, so an edge can be missing here and still exist.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from nightshift_core.components import ComponentId
from nightshift_telemetry.safe import SafeSpan
from nightshift_telemetry.schema import SCHEMA


@dataclass
class Calls:
    """What was seen in one part of the incident."""

    durations: list[float] = field(default_factory=list)
    errors: int = 0

    def add(self, span: SafeSpan) -> None:
        self.durations.append(span.duration_ms)
        self.errors += span.status == "error"


@dataclass
class Edge:
    caller: ComponentId
    callee: ComponentId
    before: Calls = field(default_factory=Calls)
    after: Calls = field(default_factory=Calls)


@dataclass(frozen=True)
class ServiceGraph:
    edges: list[Edge]
    lost_parents: int  # Spans that name a parent that wasn't recorded.


def build_graph(spans: Sequence[SafeSpan], onset: float) -> ServiceGraph:
    owners = {(span.trace_id, span.span_id): span.service for span in spans}
    edges: dict[tuple[ComponentId, ComponentId], Edge] = {}
    lost = 0

    def add(caller: ComponentId, callee: ComponentId, span: SafeSpan) -> None:
        edge = edges.setdefault((caller, callee), Edge(caller, callee))
        (edge.before if span.time < onset else edge.after).add(span)

    for span in spans:
        if span.parent_id is not None:
            caller = owners.get((span.trace_id, span.parent_id))
            lost += caller is None
            if caller is not None and caller is not span.service:
                add(caller, span.service, span)
        store = SCHEMA.store_of(span.operation)
        if store is not None and store is not span.service:
            add(span.service, store, span)
    return ServiceGraph([edges[key] for key in sorted(edges)], lost)
