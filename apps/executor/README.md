# apps/executor

- **Purpose:** the only code that can change the lab. It rechecks each signed approval before applying a listed action.
- **May depend on:** `packages/core`.
- **Must never contain or import:** `packages/agent`, LLM calls, a shell, or delete, exec, arbitrary patch or arbitrary SQL actions.
