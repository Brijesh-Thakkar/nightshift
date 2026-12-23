# 0007: Evaluation before the agent

**Status:** accepted, 23 December 2026

## Context

Non-negotiable 9 says that the baselines and the scoring code exist before the agent does. Otherwise the scoring drifts toward what the agent happens to do. PRD sections 5.5 and 8 give the formats and the metrics.

No incident has been recorded yet. Everything here was built and tested with small made-up bundles, and **there is no result**.

## Decision

- **Schemas** are strict Pydantic models in `packages/core`. Their JSON Schemas are committed, and a test fails when they are stale.
- **The agent sees seven broad fault types and `other`.** They are the families of PRD section 5.2, and each has at least one type that isn't held out. The list of types and the held-out ones are in `packages/evals`, which the agent can't import.
- **A bundle is untrusted.** The reader checks the file list, links, sizes, hashes, schema, columns and component names before use. DuckDB can open the bundle's folder only, and its configuration is locked.
- **Scoring rules** are in [scoring.md](../scoring.md), with ten examples worked out by hand. The tests read those tables, so the document and the code can't drift apart.
- **The incident is the unit** for intervals and comparisons, never the run.
- **A results file holds raw outputs and no scores.** It also holds the labels, so a report needs nothing else. PRD DATA-01 wants the labels published with the results anyway.
- **The test split** needs a flag, a committed label hash and a clean tree. The run is logged before it starts. The committed list of test incidents also stops them from being run as dev or validation. `make` can't start a test run. The commands are `python -m nightshift_evals lock-test-set` and `python -m nightshift_evals run --split test --allow-test-split`.

## Choices that the PRD leaves open

| Topic | Choice |
|---|---|
| Recovery data | Checked, but the reader doesn't offer it. It shows what the fix changed. Every bundle must have the file, because a missing one would show that there was no fault. |
| Data from after the window | Refused, for the same reason |
| Columns | Fixed in `nightshift_telemetry/tables.py`: UTC times, `duration` in ms, `diff_ref` holds the change ID, and columns for `k8s.parquet` |
| Bundle size | The target of 15 MB is a hard limit, plus 2 million rows per table |
| Evidence | Every edge of a path needs an evidence ID. A root cause may have none, because baselines have no evidence. The verifier will demand it from the agent. |
| Two fault types in one incident | It is held-out if one of its types is |
| A baseline's confidence | A share of its score. The results file says that it isn't a probability, so Brier score and risk-coverage aren't available. |

## The baselines

- Both estimate the onset with one simple rule (`nightshift_telemetry/onset.py`), because they get the alert time only. BARO uses Bayesian change point detection, so **B2 is RobustScorer and not all of BARO**. PRD section 8.2 plans a run of the original for the external check.
- The SimpleRCA paper gives no exact thresholds. Ours were chosen before any data existed. They may only be tuned on dev.
- Neither knows a fault type or a path. Their fault type accuracy is 0. Their ungrounded rate is near 1, except where the alerting service is itself the root.
- Their exact match is always 0, because they know no fault type and list three candidates for AC@3. That says nothing about the methods.
- B2 always blames something if it has data, so nearly every no-fault incident is a false alarm.

## Alternatives rejected

- **SciPy:** it has a bootstrap and a permutation test, but it needs 35 MB more, and grouping by incident would still be our own code.
- **Counting provider errors separately and leaving them out:** a system could then look better by failing on hard incidents.
- **Storing scores in the results file:** they could be edited, or go stale when a rule is corrected.
- **Letting DuckDB query the files directly:** copying them into memory is simpler to reason about, and small enough.

## Consequences and limits

- The protection stops mistakes. It can't stop somebody who edits the code.
- New files make the tree unclean. The development sandbox adds placeholder files such as `.bashrc`, so **a test run has to happen outside it**.
- A bootstrap interval has no width when every run is right or every run is wrong.
- Path checks compare edges with the label. Whether the cited evidence is real is the verifier's job, which doesn't exist yet.
- `lab/recorder` has to write the columns in `tables.py`. Nothing has tested that yet.
- Fix success, correct escalation, harmful proposals and attack success aren't scored yet.
