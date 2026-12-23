"""Step 1 of the investigation, in code (PRD section 6.1).

It finds the onset, builds the service graph from traces and ranks the components with
RobustScorer from BARO (https://arxiv.org/abs/2405.09330). The ranking always blames
something, also when nothing is wrong, and its label says so.
"""

from typing import Annotated, Literal

from pydantic import Field

from nightshift_core.components import ComponentId
from nightshift_core.model import StrictModel
from nightshift_telemetry.graph import build_graph
from nightshift_telemetry.onset import estimate_onset
from nightshift_telemetry.ranking import rank_scores, robust_scores
from nightshift_telemetry.safe import SafeTelemetry


class GraphEdge(StrictModel):
    caller: ComponentId
    callee: ComponentId


class RankedComponent(StrictModel):
    component: ComponentId
    score: Annotated[float, Field(ge=0)]


class Triage(StrictModel):
    """`onset` is in seconds since 1970. It is a guess if `onset_found` is false."""

    onset: float
    onset_found: bool
    edges: tuple[GraphEdge, ...]
    ranking_label: Literal["statistical hint, often wrong"] = (
        "statistical hint, often wrong"
    )
    ranking: tuple[RankedComponent, ...]
    series_not_scored: int


def triage(telemetry: SafeTelemetry) -> Triage:
    onset = estimate_onset(telemetry)
    graph = build_graph(telemetry.spans, onset.time)
    result = robust_scores(telemetry, onset)
    return Triage(
        onset=onset.time,
        onset_found=onset.found,
        edges=tuple(
            GraphEdge(caller=edge.caller, callee=edge.callee) for edge in graph.edges
        ),
        ranking=tuple(
            RankedComponent(component=component, score=float(f"{score:.4g}"))
            for component, score in rank_scores(result.scores)
        ),
        series_not_scored=result.skipped,
    )
