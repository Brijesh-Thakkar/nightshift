# packages/evals

- **Purpose:** scoring, baselines, statistics and the red-team suite.
- **May depend on:** `packages/core`, `packages/telemetry` and `packages/agent`. Only its scoring code may read incident labels.
- **Must never contain or import:** an LLM judge that decides if a diagnosis is right, tuning on test incidents, or invented results.
