# packages/telemetry

- **Purpose:** live and replay backends, the read-only typed tools, and the sanitizer between them.
- **May depend on:** `packages/core`.
- **Must never contain or import:** write access, a general query tool, SQL, PromQL or LogQL written by a model, or a path around the sanitizer.

## How it fits together

`backend.py` (raw) → `sanitizer.py` and `safe.py` → `tools/` → `toolbox.py` (the only door)

- **Use:** `open_replay(folder)` gives a `Toolbox`. `call(tool, arguments)` runs a tool, `triage()` is step 1 of the investigation, and `confirms(evidence)` runs a stored query again.
- **New field, metric or route:** add it to `telemetry_schema.yaml`. Until then it is untrusted and shown as a placeholder.
- **New log message in the shop:** run `make log-templates`.
- **New backend:** add it to `BACKENDS` in `tests/test_tool_contract.py`.
- **Runbooks:** `runbooks/*.md`, one topic for each file. They say how to check something, and never name a fault or a fix.
- **Raw values:** `operator_view.py`, for people only. The agent can't import it.

[ADR 0009](../../docs/adr/0009-tools-and-sanitizer.md) has the reasons.
