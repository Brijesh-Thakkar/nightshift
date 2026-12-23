"""Turn a baseline's ranking into the diagnosis format that the agent also uses."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from nightshift_core.components import ComponentId, kind_of
from nightshift_core.diagnosis import Diagnosis, FaultCategory, RootCause, Verdict
from nightshift_telemetry.onset import Onset
from nightshift_telemetry.ranking import rank_scores

TOP = 3  # AC@3 looks no further.


def to_diagnosis(
    scores: Mapping[ComponentId, float],
    reasons: Mapping[ComponentId, str],
    onset: Onset,
    *,
    when_empty: Verdict,
    notes: Sequence[str] = (),
) -> Diagnosis:
    """List the components with the highest scores. Ties follow the component list.

    A baseline knows no fault type, path or evidence, and the answer claims none.
    `confidence` is the share of the total score. It is not a probability.
    """
    ranked = [component for component, _ in rank_scores(scores)]
    whole = sum(scores[component] for component in ranked)
    unknowns = list(notes)
    if not onset.found:
        unknowns.append(
            "No onset was found, so it is set to a minute before the alert."
        )
    return Diagnosis(
        schema_version="1.0",
        verdict=Verdict.FAULT if ranked else when_empty,
        root_causes=tuple(
            RootCause(
                rank=rank,
                component_id=component,
                component_kind=kind_of(component),
                fault_type=FaultCategory.OTHER,
                mechanism=reasons[component],
                onset=datetime.fromtimestamp(onset.time, UTC),
                confidence=min(1.0, scores[component] / whole),
                evidence_ids=(),
            )
            for rank, component in enumerate(ranked[:TOP], 1)
        ),
        propagation=(),
        rejected_hypotheses=(),
        proposed_actions=(),
        unknowns=tuple(unknowns),
    )
