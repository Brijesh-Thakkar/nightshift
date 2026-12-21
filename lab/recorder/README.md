# lab/recorder

- **Purpose:** writes incident bundles and checks that they are valid, free of secrets and free of answer leaks.
- **May depend on:** `packages/core` and `packages/telemetry`. It reads ground truth as data, not by importing `lab/faults`.
- **Must never contain or import:** `packages/agent`, `lab/faults`, recorded secrets, or labels stored inside a bundle.
