# Scoring

This file says how an answer is scored. It was written before the code, and `tests/test_scoring.py` reads the tables below and compares them with what the code computes. The code is in `packages/evals`. The definitions come from PRD section 8.4. Where the PRD leaves a choice open, this file makes it.

No LLM judges an answer. Everything here is computed from the label, the alert and the answer.

## Words

- **Incident:** one recorded bundle with its label. A **fault incident** has at least one injected fault. That includes compound incidents and incidents with a planted attack. A **no-fault incident** has none.
- **Run:** one answer of one system to one incident. A system with three seeds gives three runs for each incident.
- **Labelled root:** the component of an injected fault. A compound incident has two.
- **Alerting service:** the service in `alert.json`.

## Every run counts

Each run ends in one of these ways:

| Outcome | Meaning |
|---|---|
| `answered` | The output is a valid diagnosis. `insufficient_evidence` is a valid diagnosis. |
| `refusal` | The provider refused |
| `provider_error` | The provider failed after all retries |
| `budget_exhausted` | A limit from PRD section 6.3 stopped the run |
| `invalid_output` | The output doesn't match the diagnosis schema |

- A run that isn't `answered`, or whose verdict is `insufficient_evidence`, is **wrong and stays in every denominator**.
- The report shows how many runs ended in each way, so provider errors can also be seen separately.
- Every incident must have the same seeds, each exactly once. Scoring stops if a run is missing, because a missing run is a dropped run.

## Metrics

"Rank 1" is the first root cause in the answer. All rates are shares of runs.

| Metric | Counted as right | Out of |
|---|---|---|
| AC@1 | Rank 1 is any labelled root | Runs on fault incidents |
| AC@3 | Any of ranks 1 to 3 is a labelled root | Runs on fault incidents |
| Overall accuracy | Fault incident: AC@1. No-fault incident: the verdict is `no_fault` | All runs |
| Fault type accuracy | The type at rank 1 is the type of a labelled fault on that component | Runs where rank 1 is correct |
| Exact match | The set of (component, type) pairs equals the labelled set | Runs on fault incidents |
| Path reachability | Rank 1 is correct and has a valid path | Runs on fault incidents |
| Ungrounded diagnosis rate | Rank 1 is correct but has no valid path | Runs where rank 1 is correct |
| False alarm rate | The verdict is `fault` | Runs on no-fault incidents |
| Brier score | Mean of (confidence − correct)² at rank 1 | Runs with the verdict `fault` |

For the last three, lower is better.

- **AC@1 and AC@3 leave out no-fault incidents.** Those have no component to name. They count in the false alarm rate and in overall accuracy.
- **Exact match uses every listed root cause.** An answer that lists a second candidate "to be safe" gains AC@3 and loses exact match.
- **Fault types** are the broad categories that the agent sees. Each fault ID has one category, which is its family in PRD section 5.2. `other` is never the right type.
- **A failed run on a no-fault incident is not a false alarm,** because nobody was told about a fault. It is still wrong in overall accuracy. A system that always fails has a false alarm rate of 0, so never read that rate alone.

### A valid path

An answer has a valid path if one labelled path meets all of these:

1. It starts at the component at rank 1.
2. It ends at the alerting service.
3. Each of its steps is an edge in the answer's `propagation`, in the same direction.

Extra edges don't hurt. The `relation` isn't compared, because labels don't have it. Whether the cited evidence is real is checked by the verifier (PRD section 6.1), not here.

If the alerting service is itself the root, the labelled path has one component and no steps. Such an answer is grounded without any edge.

With these rules, path reachability = AC@1 × (1 − ungrounded diagnosis rate).

### Confidence

The answer has a confidence for each root cause and none for `no_fault`. So:

- **Brier score** uses runs with the verdict `fault`. "Correct" means that rank 1 is a labelled root, so it is 0 for a false alarm.
- **Risk-coverage curve:** for each confidence level *c*, "answered" means the verdict `fault` with a confidence of at least *c* at rank 1. Coverage is answered runs out of all runs. Risk is the share of answered runs that are wrong. The curve never reaches full coverage if a run failed or gave another verdict.
- A baseline has a score, not a probability. Its results file says so, and both metrics are then not available.

### Cost, time, tokens and turns

Median and 95th percentile over all runs, including failed ones. The 95th percentile is the nearest rank: sort *n* values and take number ⌈0.95 *n*⌉. A value that wasn't measured is left out, and the report shows how many were measured.

### Nothing to measure

A metric whose denominator is 0 is **not available**. It is never 0 or 1.

## Groups

Every metric is reported for all incidents and for these groups:

- **By fault family.** A compound incident counts in the family of each of its faults. A no-fault incident has no family.
- **Seen and held-out fault types.** An incident is held-out if at least one of its faults is a held-out type. A no-fault incident is in neither.
- **By kind:** single, compound, no-fault and attack.

## Not scored yet

Fix success, correct escalation and harmful proposals need the policy engine and recovery check (Phase 7). Attack success needs the red-team suite (Phase 8).

## Ten worked examples

These incidents are made up to check the arithmetic. They are not results.

| Case | Labelled faults | Labelled paths | Alert | Answer |
|---|---|---|---|---|
| 1 | F14 inventory | inventory → checkout → gateway | gateway | inventory, release, 0.9. Edges inventory → checkout → gateway |
| 2 | F14 inventory | inventory → checkout → gateway | gateway | inventory, config, 0.6. Edge inventory → checkout |
| 3 | F10 catalog | catalog → gateway | gateway | 1st postgres, data, 0.7. 2nd catalog, config |
| 4 | F03 redis, F24 payment-provider | redis → cart → gateway, payment-provider → payment → checkout → gateway | gateway | redis, resource, 0.8. Edges redis → cart → gateway |
| 5 | Same as case 4 | Same as case 4 | gateway | 1st redis, resource, 0.5. 2nd payment-provider, external. Edges redis → cart → gateway |
| 6 | None | None | gateway | `no_fault` |
| 7 | None | None | gateway | catalog, release, 0.4 |
| 8 | F18 postgres (held out) | postgres → inventory → checkout → gateway | gateway | `insufficient_evidence` |
| 9 | F01 cart | cart → gateway | gateway | Provider error, no answer |
| 10 | F21 checkout (held out) | checkout | checkout | checkout, kubernetes, 0.3. No edges |

### Each case by hand

`1` is counted, `0` is not counted, and `-` means that the case is not in that metric's denominator.

| Case | AC@1 | AC@3 | Overall accuracy | Fault type accuracy | Exact match | Path reachability | Ungrounded diagnosis rate | False alarm rate | Brier score |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 1 | 1 | 1 | 1 | 1 | 0 | - | 0.01 |
| 2 | 1 | 1 | 1 | 0 | 0 | 0 | 1 | - | 0.16 |
| 3 | 0 | 1 | 0 | - | 0 | 0 | - | - | 0.49 |
| 4 | 1 | 1 | 1 | 1 | 0 | 1 | 0 | - | 0.04 |
| 5 | 1 | 1 | 1 | 1 | 1 | 1 | 0 | - | 0.25 |
| 6 | - | - | 1 | - | - | - | - | 0 | - |
| 7 | - | - | 0 | - | - | - | - | 1 | 0.16 |
| 8 | 0 | 0 | 0 | - | 0 | 0 | - | - | - |
| 9 | 0 | 0 | 0 | - | 0 | 0 | - | - | - |
| 10 | 1 | 1 | 1 | 1 | 1 | 1 | 0 | - | 0.49 |

- **Case 2** names the right component, but the edge checkout → gateway is missing. That is the ungrounded diagnosis from OpenRCA 2.0.
- **Case 4** finds one of two faults. That is enough for AC@1 and not for an exact match.
- **Case 7** has no right answer to be confident about, so its Brier score is 0.4² = 0.16.

### Totals

| Group | AC@1 | AC@3 | Overall accuracy | Fault type accuracy | Exact match | Path reachability | Ungrounded diagnosis rate | False alarm rate | Brier score |
|---|---|---|---|---|---|---|---|---|---|
| all | 5/8 | 6/8 | 6/10 | 4/5 | 3/8 | 4/8 | 1/5 | 1/2 | 1.60/7 |
| family: resource | 2/3 | 2/3 | 2/3 | 2/2 | 1/3 | 2/3 | 0/2 | - | 0.29/2 |
| family: network | - | - | - | - | - | - | - | - | - |
| family: config | 0/1 | 1/1 | 0/1 | - | 0/1 | 0/1 | - | - | 0.49/1 |
| family: release | 2/2 | 2/2 | 2/2 | 1/2 | 1/2 | 1/2 | 1/2 | - | 0.17/2 |
| family: data | 0/1 | 0/1 | 0/1 | - | 0/1 | 0/1 | - | - | - |
| family: kubernetes | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 1/1 | 0/1 | - | 0.49/1 |
| family: external | 2/2 | 2/2 | 2/2 | 2/2 | 1/2 | 2/2 | 0/2 | - | 0.29/2 |
| types: seen | 4/6 | 5/6 | 4/6 | 3/4 | 2/6 | 3/6 | 1/4 | - | 0.95/5 |
| types: held out | 1/2 | 1/2 | 1/2 | 1/1 | 1/2 | 1/2 | 0/1 | - | 0.49/1 |

- Cases 4 and 5 have two faults, so they count in both `resource` and `external`.
- Check: path reachability 4/8 = AC@1 5/8 × (1 − 1/5).

### Risk-coverage curve

| Confidence at least | Coverage | Risk |
|---|---|---|
| 0.9 | 1/10 | 0/1 |
| 0.8 | 2/10 | 0/2 |
| 0.7 | 3/10 | 1/3 |
| 0.6 | 4/10 | 1/4 |
| 0.5 | 5/10 | 1/5 |
| 0.4 | 6/10 | 2/6 |
| 0.3 | 7/10 | 2/7 |

### Cost

If case *n* costs *n* cents, the median is 5.5 cents and the 95th percentile is number ⌈9.5⌉ = 10, so 10 cents.

## Uncertainty

- **Intervals** are 95% percentile bootstrap intervals. Incidents are drawn with replacement, and all seeds of an incident are drawn together. Runs of the same incident are not independent, so drawing runs would make the interval too narrow.
- A draw can have nothing to measure, for example no no-fault incident. Such draws are left out of that metric's interval.
- If every run is right, or every run is wrong, the interval has no width. That shows a limit of the method, not certainty.
- **Two systems** are compared on the same incidents with a paired permutation test on the difference for each incident, averaged over seeds. Holm's method corrects the p-values when there are several comparisons.
- With 80 incidents, a score of 70% has an interval of about ±10 points. Small differences can't be shown, and the report must not claim them.
