# lab/recorder

- **Purpose:** writes incident bundles and checks that they are valid, free of secrets and free of answer leaks.
- **May depend on:** `packages/core`, `packages/telemetry` and ground truth from `lab/faults`.
- **Must never contain or import:** `packages/agent`, recorded secrets, or labels stored inside a bundle.
