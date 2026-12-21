# lab/faults

- **Purpose:** fault definitions and the injector, which runs where the agent can't see it.
- **May depend on:** `packages/core` and the manifests in `lab/deploy`.
- **Must never contain or import:** `packages/agent`, or targets outside this project's own lab. The agent must never import this directory.
