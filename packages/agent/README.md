# packages/agent

- **Purpose:** the agent loop, hypothesis ledger, verifier, LLM gateway and versioned prompts.
- **May depend on:** `packages/core` and `packages/telemetry`.
- **Import boundary:** it cannot import `apps/executor` or `lab/faults`.
- **Must never contain:** write credentials, a shell, `kubectl`, raw SQL, a general HTTP tool, or incident labels.
