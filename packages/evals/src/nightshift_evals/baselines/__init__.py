"""Baselines that use no LLM (PRD section 8.3).

A baseline gets an open bundle, and nothing else. It can't read a label or an
injection time. It knows when the alert fired, and has to estimate the rest.
"""

from collections.abc import Callable

from nightshift_core.diagnosis import Diagnosis
from nightshift_evals.baselines import robust_scorer, simple_rca
from nightshift_telemetry.bundle import Bundle

type Baseline = Callable[[Bundle], Diagnosis]

BASELINES: dict[str, Baseline] = {
    "b1-simple-rca": simple_rca.diagnose,
    "b2-robust-scorer": robust_scorer.diagnose,
}
