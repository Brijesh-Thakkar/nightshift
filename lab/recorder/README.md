# lab/recorder

- **Purpose:** writes incident bundles and checks that they are valid, free of secrets and free of answer leaks.
- **May depend on:** `packages/core` and `packages/telemetry`. It reads ground truth as data, not by importing `lab/faults`.
- **Must never contain or import:** `packages/agent`, `lab/faults`, recorded secrets, or labels stored inside a bundle.

| Module | What it does |
|---|---|
| `metrics.py` | The recorded metrics: a query, a name from `telemetry_schema.yaml` and its labels |
| `export.py` | Reads Prometheus, Loki and Jaeger into the tables of a bundle |
| `settings_text.py` | Turns a change's diff into `pool_size: 4 -> 1` |
| `impact.py` | The impact gate, the alert that fired and the recovery |
| `writer.py` | Writes the files, with a limit of 15 MB |
| `checks.py` | Everything a bundle has to pass |
| `outcome.py` | Why an incident was rejected, and the rejection rate |

See [ADR 0011](../../docs/adr/0011-incidents.md).
