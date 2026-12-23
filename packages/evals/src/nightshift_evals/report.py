"""Build the report from results files, and from nothing else (PRD section 8.4)."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from itertools import combinations
from pathlib import Path

from nightshift_agent.steps import Verification
from nightshift_evals.results import ResultsError, ResultsFile, load_results
from nightshift_evals.runs import Outcome
from nightshift_evals.scoring import (
    GROUPS,
    Metric,
    ScoredRun,
    in_group,
    quantiles,
    rate,
    risk_coverage,
    total,
)
from nightshift_evals.statistics import (
    Comparison,
    bootstrap_interval,
    holm,
    paired_permutation_test,
)

NOT_AVAILABLE = "not available"
COMPARED = (Metric.AC1, Metric.OVERALL)


class ReportError(Exception):
    """There is nothing valid to report."""


def build_report(paths: Sequence[Path]) -> str:
    if not paths:
        raise ReportError("there are no results files yet")
    try:
        files = {path.name: load_results(path) for path in sorted(paths)}
    except ResultsError as error:
        raise ReportError(str(error)) from error
    lines = [
        "# Evaluation report",
        "",
        "Built from results files by `make eval-report`. docs/scoring.md has the "
        "definitions. Brackets show 95% bootstrap intervals over incidents, and *n* "
        "counts runs. Small differences between systems prove nothing.",
    ]
    for name, file in files.items():
        lines += _section(name, file)
    lines += _comparisons(files)
    return "\n".join(lines) + "\n"


def _section(name: str, file: ResultsFile) -> list[str]:
    scored = file.scored()
    tree = "" if file.git_clean else ", with uncommitted changes"
    outcomes = Counter(run.outcome for run in scored)
    return [
        "",
        f"## {_title(file)}",
        "",
        f"- File: `{name}`",
        f"- Model: {file.system.model or 'none'}",
        f"- Prompt SHA-256: {file.system.prompt_sha256 or 'none'}",
        f"- Git commit: `{file.git_commit}`{tree}",
        f"- Dataset SHA-256: `{file.dataset_sha256}`",
        f"- Incidents: {len(file.incidents)}. Seeds: {list(file.seeds)}",
        "",
        *_table(
            ["Group", *Metric],
            [
                [group, *(_cell(in_group(scored, group), metric) for metric in Metric)]
                for group in GROUPS
            ],
        ),
        "",
        "Every outcome except `answered` counts as wrong.",
        "",
        *_table(
            ["Outcome", "Runs"],
            [[item.value, str(outcomes[item])] for item in Outcome],
        ),
        "",
        *_usage(scored),
        "",
        *_checks(file),
        *_curve(scored),
    ]


def _checks(file: ResultsFile) -> list[str]:
    """An answer that failed its verification still counts, so this must show it."""
    agents = [run.agent for run in file.runs if run.agent]
    if not agents:
        return []
    found = Counter(agent.verification for agent in agents)
    rows = [[item.value, str(found[item])] for item in Verification]
    return [*_table(["Verification", "Runs"], rows), ""]


def _title(file: ResultsFile) -> str:
    model = f" with {file.system.model}" if file.system.model else ""
    return f"{file.system.name}{model}, {file.split.value} split"


def _cell(scored: Sequence[ScoredRun], metric: Metric) -> str:
    value, interval = rate(scored, metric), bootstrap_interval(scored, metric)
    if value is None or interval is None:
        return NOT_AVAILABLE
    count = total(scored, metric)[1]
    return f"{value:.3f} ({interval.low:.3f} to {interval.high:.3f}), n={count}"


def _usage(scored: Sequence[ScoredRun]) -> list[str]:
    usages = [run.usage for run in scored]
    measured: dict[str, list[float | None]] = {
        "Cost in USD": [u.cost_usd for u in usages],
        "Time in seconds": [u.wall_seconds for u in usages],
        "Input tokens": [u.input_tokens for u in usages],
        "Output tokens": [u.output_tokens for u in usages],
        "Turns": [u.turns for u in usages],
    }
    rows = []
    for name, values in measured.items():
        found = quantiles(values)
        if found is None:
            rows.append([name, NOT_AVAILABLE, NOT_AVAILABLE, "0"])
        else:
            numbers = [f"{found.median:.4g}", f"{found.p95:.4g}", str(found.measured)]
            rows.append([name, *numbers])
    return _table(["Per run", "Median", "95th percentile", "Measured runs"], rows)


def _curve(scored: Sequence[ScoredRun]) -> list[str]:
    curve = risk_coverage(scored)
    if curve is None:
        return [f"Risk-coverage curve: {NOT_AVAILABLE}."]
    return _table(
        ["Confidence at least", "Coverage", "Risk"],
        [[f"{p.confidence:g}", f"{p.coverage:.3f}", f"{p.risk:.3f}"] for p in curve],
    )


def _comparisons(files: dict[str, ResultsFile]) -> list[str]:
    """Compare every pair of files on the same data, corrected within that data."""
    same_data: dict[str, list[str]] = defaultdict(list)
    for name, file in files.items():
        same_data[file.dataset_sha256].append(name)
    lines: list[str] = []
    for names in same_data.values():
        scored = {name: files[name].scored() for name in names}
        found: list[tuple[str, str, Metric, Comparison]] = [
            (a, b, m, paired_permutation_test(scored[a], scored[b], m))
            for a, b in combinations(names, 2)
            for m in COMPARED
            if total(scored[a], m)[1]
        ]
        corrected = holm([result.p_value for *_, result in found])
        lines += [
            f"| {_title(files[a])} (`{a}`) | {_title(files[b])} (`{b}`) | {m} | "
            f"{r.difference:+.3f} | {r.p_value:.3f} | {p:.3f} | {r.incidents} |"
            for (a, b, m, r), p in zip(found, corrected, strict=True)
        ]
    if not lines:
        return []
    head = ["First", "Second", "Metric", "Difference", "p", "p (Holm)", "Incidents"]
    return [
        "",
        "## Comparisons",
        "",
        "Paired permutation tests on the same incidents. Holm's method corrects for "
        "all comparisons on the same data.",
        "",
        *_table(head, []),
        *lines,
    ]


def _table(head: Iterable[str], rows: Iterable[Sequence[str]]) -> list[str]:
    names = list(head)
    return [
        f"| {' | '.join(names)} |",
        f"|{'---|' * len(names)}",
        *(f"| {' | '.join(row)} |" for row in rows),
    ]
