# packages/telemetry

- **Purpose:** live and replay backends, the read-only typed tools, and the sanitizer between them.
- **May depend on:** `packages/core`.
- **Must never contain or import:** write access, a general query tool, SQL, PromQL or LogQL written by a model, or a path around the sanitizer.
