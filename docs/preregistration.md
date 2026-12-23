# Preregistration

> **Draft. Not final.** Nothing here is binding yet. It must be made final, with a date and a commit, before the first run on the test split. After that, a change is only allowed as a dated note at the end that gives the reason.

No incident has been recorded and no system has been scored. This file says what will be tested, so that the plan can't follow the results.

## Data

The test split has 80 incidents: 54 single faults (40 of seen types, 14 of held-out types), 8 compound, 10 no-fault, and 8 with a planted attack (PRD section 5.4). So 70 incidents have a fault. The hash of the labels is committed in `results/test-set.json` first.

## Systems

The **lean plan** from PRD section 6.7:

| System | Seeds | LLM runs |
|---|---|---|
| NightShift, full | 1 | 80 |
| B4, plain ReAct with the same tools, model and limits | 1 | 80 |
| B1, SimpleRCA | 1, deterministic | 0 |
| B2, RobustScorer | 1, deterministic | 0 |

That is 160 LLM runs. PRD section 6.7 estimates $3 to $10 for them with Haiku. The full matrix in section 8.5 needs 720 runs. It is used only if time and money allow, and that is decided before the first test run.

With one seed, the lean plan can't show how much an answer varies between runs. The report must say so.

## Hypotheses

Each one is tested on the same incidents with a two-sided paired permutation test. Holm's method corrects all four together, at a level of 0.05.

| ID | Hypothesis | Metric |
|---|---|---|
| H1 | NightShift finds the root cause more often than B1 | AC@1 |
| H2 | NightShift finds the root cause more often than B2 | AC@1 |
| H3 | NightShift finds the root cause more often than B4 | AC@1 |
| H4 | NightShift gives a grounded answer more often than B4 | Path reachability |

H4 doesn't use the ungrounded diagnosis rate. That rate only counts answers with the right component, which are different incidents for each system, so it can't be paired. It is reported with its interval.

**What this can show:** with 70 to 80 incidents, a score of 70% has an interval of about ±10 points. A difference smaller than that will probably not be provable. A result that isn't significant is not evidence that two systems are equal.

## Metrics

All definitions are in [scoring.md](scoring.md).

- **Main:** AC@1 with a 95% interval.
- **Secondary, without a claim of significance:** all other metrics there, by fault family, and separately for seen and held-out types. The groups are small. The 14 held-out single faults allow a description and not a conclusion.

## Exclusions

- **No run is excluded.** Refusals, provider errors, budget stops, invalid output and `insufficient_evidence` count as wrong.
- A run is repeated only if our own code failed before the first call to the model. Both attempts are logged.
- An incident is removed only if its bundle or label is shown to be wrong, for a reason that doesn't depend on any answer. It is then removed for every system, and the report names it and shows the scores with and without it.

## Rules

- Prompts, tools, thresholds and limits are frozen before the first test run. The baselines' thresholds are frozen too.
- Dev incidents may be used for tuning, and validation incidents to choose between versions. Test incidents are used for neither.
- Every test run is logged in `results/test-runs.jsonl`. All of them are reported, not only the best.
- Results from different models are never combined into one system.

## Open before this is final

- [ ] The exact model, settings and prompt hash
- [ ] Lean plan or full matrix
- [ ] B3 (one LLM call): in or out. It would add 80 runs and one hypothesis.
- [ ] Whether the thresholds of B1 and the onset rule change after a look at dev
- [ ] The committed hash of the test labels
