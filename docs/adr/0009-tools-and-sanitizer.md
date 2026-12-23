# 0009: Read-only tools and the sanitizer

**Status:** accepted, 24 December 2026

## Context

The agent investigates with fixed tools and never sees raw telemetry (PRD sections 6.1, 6.2 and 6.5, AGT-01 to AGT-06). Planted text in telemetry misled agents in about 90% of the attacks in [When AIOps Become "AI Oops"](https://arxiv.org/abs/2508.06394). Replacing untrusted fields stopped them.

No incident has been recorded yet. Everything here was tested with made-up incidents, and **there is no result**. There is also no LLM and no live backend yet.

## Decision

- **Four layers:** backend, `SafeTelemetry`, tools, `Toolbox`. Tools are written for sanitized types only, so mypy refuses a raw record. The agent may import `toolbox`, `triage` and `answer`, and a test checks it.
- **Unlisted means untrusted.** `telemetry_schema.yaml` lists what can be trusted. The paper does it the other way round. It trusts whatever its fuzzer didn't reach.
- **Trust isn't enough.** A trusted value must also match its declared shape or list. A raw path in a span's name is replaced, because it isn't one of the shop's routes.
- **Placeholder numbers are hashes** of the incident ID, the field and the value, with ten digits. Nothing has to be stored, and the verifier gets the same text in another process.
- **Secrets get no number.** The number of a weak password could be used to check guesses, so the whole value becomes `[REDACTED]`.
- **Raw values** are only in `operator_view.py`. import-linter keeps the agent and its worker out, also through indirect imports.
- **Evidence** is the tool, its arguments and a hash of the whole answer before it was cut. `Toolbox.confirms` runs it again.
- **Five statuses:** `anomaly`, `no_anomaly`, `no_data`, `inconclusive` and `info`. A metric that stops halfway is `inconclusive`, never normal.
- **Onset and RobustScorer** moved from `packages/evals` to `packages/telemetry`. Both baselines gave the same answers before and after on 24 random made-up incidents.

## Choices that the PRD leaves open

| Topic | Choice |
|---|---|
| Token count | An estimate without a tokenizer: one for every three letters, and one for every digit and sign. It is meant to be too high. |
| Repeated call | Returns the earlier ID, status and a note, but not the content again |
| Normal | The time before the estimated onset. Abnormal is more than 3 IQRs from its median, for two samples in a row. |
| Changes | The bundle has no column for a diff. Known settings are read from `summary`, written as `pool_size: 10 -> 4`. Other text is hidden. |
| Pod names | Always replaced. They say nothing that the service doesn't. |
| Dependencies on stores | Taken from span names such as `SELECT` or `HSET`. `GET` and `DELETE` are ambiguous, because HTTP calls use them too, so they show no dependency. |
| Runbooks | In the Python package, not in `docs/runbooks`, because a deployed worker has no `docs` folder. The search counts words. |
| Log templates | A copy of `lab/services/log_templates.json`. `make log-templates` writes both, and a test fails if they differ. |

## Alternatives rejected

- **Numbers in order of appearance,** such as `USER_AGENT_7`: shorter, but they depend on which query ran first, so evidence couldn't be compared later.
- **Detecting attacks in the text:** the paper shows that detectors miss them.
- **Filtering in SQL for each call:** more code and more places for a leak. Reading each table once is fast enough: 200,000 spans took about 5 seconds, and later calls well under one.
- **A tokenizer package:** one more dependency, and right for one model only.

## Consequences and limits

- **The recorder must use the names in the schema.** Unknown metric names appear as `METRIC_…`. The agent can query them, but not understand them. The names of change kinds, actor roles and pod reasons are guesses until the lab writes them.
- **Trust depends on the source.** Somebody who can change the shop's code or a bundle can put words into a trusted name, such as a logger's. The bundle's hashes cover the second case.
- **The sanitizer hides text, not effects.** An attacker can still cause real errors or load. The agent will see them.
- **Placeholders keep patterns visible,** so it shows that many requests share one user agent.
- **Two values can get the same number.** With 14,000 different values in one field, the chance that this happens at all is about 1%.
- **A call that never arrived has no edge** in the graph, because the graph comes from traces.
- **Not recorded:** locks, query text, probes and limits. The tools say so. Span attributes don't exist in a bundle either. They are sanitized for the live backend.
- **AGT-06 is partly met.** The contract tests run on replay and on a small backend in memory. The live backend has to be added to them.
- **SEC-11 is met for tool arguments.** Other boundaries have their own records.
