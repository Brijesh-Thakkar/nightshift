# 0001: Python workspace and import boundaries

**Status:** accepted, 22 December 2026

## Context

PRD section 4.5 says `packages/agent` must not import `apps/executor` or `lab/faults`, and that a test must enforce it. The agent must never reach the executor, the faults or the scoring labels, and the API must never load agent code.

## Decision

Use one uv workspace with one lock file and nine packages in `src` layout. Each package may import only what this table lists. Indirect imports count too.

| Directory | Module | May import |
|---|---|---|
| `packages/core` | `nightshift_core` | nothing in this repository |
| `packages/telemetry` | `nightshift_telemetry` | core |
| `packages/agent` | `nightshift_agent` | core, telemetry |
| `packages/evals` | `nightshift_evals` | core, telemetry, agent |
| `apps/api` | `nightshift_api` | core |
| `apps/worker` | `nightshift_worker` | core, telemetry, agent |
| `apps/executor` | `nightshift_executor` | core |
| `lab/faults` | `nightshift_faults` | core |
| `lab/recorder` | `nightshift_recorder` | core, telemetry |

- import-linter holds one `forbidden` contract per module, run by `make imports`.
- `tests/test_import_boundaries.py` holds the same table. It fails if a package's dependencies or a contract drift from it, or if a contract gains an exception.
- uv ignores package releases less than 7 days old. This is part of SEC-27, which stays incomplete until update automation exists.

## Alternatives rejected

- **One package with subfolders:** simpler, but no package could declare its own dependencies, so the API image could not leave out agent code.
- **Separate repositories or lock files:** stronger isolation, but shared schemas would need publishing and versions could drift apart.
- **A hand-written import scanner:** no extra dependency, but it would have to follow indirect imports itself, which import-linter already does.
- **A `layers` contract:** shorter, but it can't express that the API may not import telemetry or the agent while the worker may.
- **Review alone:** nothing would fail when a forbidden import is added.

## Consequences and limits

- Changing a boundary means changing the package, the contract, the test and this record together.
- import-linter reads static imports. It can't catch dynamic ones, such as `importlib.import_module` with a computed name.
- `make setup` installs all nine packages in one environment, so a dynamic import would succeed during development.
- The boundary is therefore a check on code, not a security barrier. Separate processes and credentials (ACT-04, SEC-07) must still provide that. They don't exist yet.
