# 0011: Recorded incidents

**Status:** accepted, 24 December 2026. Nothing has been accepted yet, and **there is no result**. The first run recorded three trials and rejected all of them, because the export didn't know a label that only a cluster adds to a log line.

## Context

LAB-10 to LAB-15 ask for 24 kinds of problems, each really caused on the lab, with a measured effect, a label that the agent can't see, and nothing that gives the answer away. Injected problems that nobody notices make a dataset look harder or easier than it is, so every incident has to show an effect before it counts.

## Decision

- **Three packages with one direction.** `lab/faults` knows the problems, `lab/recorder` only sees stores and tables, and `lab/faults/incident.py` joins them. The recorder can't import the problems, so it can't write one into a bundle by accident.
- **Problems happen the way they do in reality.** Settings, releases and flags go through the change tool and appear in the change log like any other change. A bad release is a real image, built from a small patch of the shop. Network problems are made in the node, outside Kubernetes, so no object in the cluster shows them.
- **A plan comes from a split, a seed and a number.** The same three always give the same plan. Slots are shuffled, but the mix of each split is exactly the PRD's.
- **Starting states aren't clues.** Some problems need a slower network or a longer history. Other incidents get these too.
- **The window ends before the fix.** The fix starts at least one second later, its changes are looked for in the bundle, and only `recovery.parquet` holds what comes after.
- **Traces are read during the run,** every 30 seconds, because Jaeger keeps a limited number. All traces with an error are kept, and 10% of the others.
- **The bundle's ID is random.** The label and the reason of a rejection go to another folder and another artifact.
- **Everything is read before anything is judged.** An unknown name fails the recording, but only after all tables were read, and one message lists all of them.
- **A failed trial keeps the stores' raw answers.** Only for the sample and the pilot, in an artifact of its own, at most 40 MB, for three days. The lab's passwords are replaced first. If they can't be read, nothing is kept. `make lab-replay` repeats the export and the checks on the file.
- **A pod that is gone counts for 30 more seconds.** Prometheus alone would show its last values for five minutes, and add up the limits and connections of the old and the new pod after each new version.
- **Every number that was asked for is counted.** A job that dies without an outcome counts as lost. The rejection rate is in the summary of each run.
- **The baselines must run, and their answer is never looked at.** A dataset without the incidents that a baseline gets wrong would be worthless.

## Changes to the PRD

These are deliberate.

| PRD | Here | Why |
|---|---|---|
| Two objectives (LAB-06) | A third: 99% of orders get their notification within 30 s | Some problems touch only what happens after an order. No customer sees an error, so LAB-12 would reject every one of them. |
| Impact: success falls by 2 points, or p95 doubles, for 60 s (LAB-12) | Or on-time notifications fall by 2 points for 60 s | The same reason |
| Recovery isn't defined | A whole minute near the normal level, within 10 minutes. For p95, below 250 ms is enough | Notifications and latency jump around at one order a second, so their middle value counts. For checkout success, every sample does. |

## Checks before a bundle is accepted

An alert that really fired and not before the onset, the impact gate, the recovery, every name in `telemetry_schema.yaml`, a search for revealing words and secrets in every value and file name, no change of the fix, a valid bundle, an answer from every tool, and a run of B1 and B2.

An incident without a problem needs an alert too, but neither an impact nor a fix.

## Alternatives rejected

- **A chaos tool such as Chaos Mesh:** its objects are visible in the cluster and name the answer.
- **Many incidents on one lab:** faster, but one would leave traces in the next.
- **Changing the telemetry afterwards:** the graphs would no longer fit together, and nobody could tell that from a real effect.
- **Repeating a rejected incident automatically:** it would hide the rejection rate.

## Consequences and limits

- **Only a runner has a cluster.** The parts that touch it were tested against stand-ins, and most problems were tried with the shop's real processes on a laptop. The export was tried there with the real Collector and stores, but with a made-up Kubernetes API.
- **The log says no type, but the number does.** The plan's code is public, so somebody with the split, the seed and the number can work out the type. The agent sees none of these, and they aren't in the bundle.
- **Artifacts of a public repository** can be downloaded by anybody who is signed in to GitHub. For three days that includes the labels of dev and validation. It must not happen with the test split, so the command and the workflow refuse it for now.
- **The pilot and pull requests show details** of a failure in the log, because they aren't part of the dataset.
- **The strength of each problem is an estimate** until the pilot ran. A type that is rejected often needs another range, and never a weaker gate.
- **The payment company's inside isn't recorded.** A real shop couldn't see it either.
- **`diff_ref` is the change's ID.** The diff itself isn't in the bundle. `summary` says what it changed, for example `pool_size: 4 -> 1`, because the agent's tools read settings from there.
