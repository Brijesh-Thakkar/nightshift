# apps/api

- **Purpose:** FastAPI control plane for sign-in, reads, policy checks and signed approvals.
- **May depend on:** `packages/core` and `packages/runs`.
- **Must never contain or import:** the LLM key, a GitHub token, `apps/executor`, or code that changes the lab.
