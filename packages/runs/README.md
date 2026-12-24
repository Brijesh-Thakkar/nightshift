# packages/runs

- **Purpose:** what the API and the worker must agree on about a run: states, limits, public events, database URLs, logs and traces.
- **May depend on:** `packages/core`.
- **Must never contain or import:** an incident's label, a prompt, a secret, or code that calls a model.
