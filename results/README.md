# results

- **Purpose:** committed evaluation results with their metadata. Every published number comes from a committed file here.
- **Holds:** `runs/`, one file for each run of a system on a split, `test-set.json`, the hash of the test labels, and `test-runs.jsonl`, the log of every test run. None exists yet.
- **May depend on:** output written by `packages/evals`.
- **Must never contain:** invented, estimated or hand-edited numbers, secrets, or results with failed runs removed.
