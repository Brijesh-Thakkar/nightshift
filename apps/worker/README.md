# apps/worker

- **Purpose:** private entry point that runs or resumes one agent investigation.
- **May depend on:** `packages/core`, `packages/runs`, `packages/telemetry` and `packages/agent`.
- **Must never contain or import:** the approval signing key, any write tool, `apps/executor` or `lab/faults`.
