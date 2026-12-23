# lab/faults

- **Purpose:** fault definitions and the injector, which runs where the agent can't see it.
- **May depend on:** `packages/core` and the manifests in `lab/deploy`.
- **Must never contain or import:** `packages/agent`, or targets outside this project's own lab. The agent must never import this directory.

| File | What it does |
|---|---|
| `src/nightshift_faults/catalogue.py` | The 24 types: how each is caused, how strong, where, its fix and its paths |
| `src/nightshift_faults/releases.py` | The patches that make a bad version of the shop |
| `src/nightshift_faults/plan.py` | A whole incident from a split, a seed and a number |
| `stage.py` | Carries out a plan's steps on the lab |
| `pod_network.py` | Delays, resets and dropped packets, made in the node |
| `incident.py` | The command: records one incident, from a normal shop to the recovery |

The scripts next to `src` may import the recorder and the scoring code, because they join them. The package in `src` may import only `packages/core`.

To record incidents, start the `record` workflow by hand. The pilot tries each type once. Then `make bundles-get RUN_ID=...` downloads the result. See [ADR 0011](../../docs/adr/0011-incidents.md).
