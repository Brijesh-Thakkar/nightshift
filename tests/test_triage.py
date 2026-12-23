"""Step 1 of the investigation gives the same ranking as baseline B2 (PRD 6.1)."""

from pathlib import Path

import pytest
from bundle_builder import BundleBuilder, example
from memory_backend import MemoryBackend
from tool_incident import incident

from nightshift_evals.baselines.robust_scorer import diagnose
from nightshift_telemetry.bundle import open_bundle
from nightshift_telemetry.toolbox import Toolbox


@pytest.mark.parametrize("builder", [incident(), example(), BundleBuilder()])
def test_the_hint_is_baseline_b2(builder: BundleBuilder, tmp_path: Path) -> None:
    with open_bundle(builder.write(tmp_path)) as bundle:
        result = Toolbox(bundle).triage()
        answer = diagnose(bundle)
    ranked = [item.component for item in result.ranking]
    assert ranked[:3] == [cause.component_id for cause in answer.root_causes]
    assert result.ranking_label == "statistical hint, often wrong"


def test_the_graph_comes_from_traces() -> None:
    result = Toolbox(MemoryBackend(incident())).triage()
    assert {(edge.caller.value, edge.callee.value) for edge in result.edges} == {
        ("gateway", "checkout"),
        ("checkout", "inventory"),
        ("checkout", "redis"),
        ("inventory", "postgres"),
    }


def test_nothing_recorded_gives_an_openly_guessed_onset() -> None:
    result = Toolbox(MemoryBackend(BundleBuilder())).triage()
    assert not result.onset_found
    assert result.ranking == ()
    assert result.edges == ()
