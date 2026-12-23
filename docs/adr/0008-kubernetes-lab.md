# 0008: The temporary Kubernetes lab

**Status:** accepted, 24 December 2026

## Context

The shop from [0006](0006-lab-shop.md) must run on Kubernetes with real telemetry, load, alerts and a change log (PRD LAB-01 to LAB-07). The cluster lives for one GitHub Actions job. Nobody here has Docker, so **CI runs the lab for the first time**. The last section lists what that leaves open.

## Decision

### The cluster

- **kind with one node.** Its version, the node image and every other image are pinned by digest. The shop's own image is built in the same job, so it has no digest to pin.
- **kubectl comes out of the node image.** It always fits the cluster and needs no download of its own.
- **Four namespaces:** `shop`, `telemetry`, `traffic` and `changes`. All enforce the "restricted" Pod Security Standard.
- **Neutral names.** The cluster is called `shop`. No object, label or log may contain a word from `scripts/shop_words.py`.
- **Component IDs are the names.** The Deployment, the container and the `app.kubernetes.io/name` label are the same as in `packages/core`.
- **Passwords are random for each cluster** and never printed. Redis has none. Network policies decide who reaches it.

### Network policies, without Calico

kind's own network plugin enforces policies, so Calico isn't needed. The smoke test proves it: catalog reaches Postgres, while cart to Postgres, notifier to gateway, gateway to Prometheus and cart to the Kubernetes API are blocked.

An earlier version of this record said that the plugin doesn't check traffic from a pod to its own node. That was wrong. The version in kind v0.33.0 checks it, and the first CI run confirmed it for the Kubernetes API.

### Telemetry

- **One Collector** receives the shop's OTLP and reads Postgres, Redis, pod states, pod events and container CPU, memory and throttling with its own receivers.
- **`service.name` is always a component ID.** For Kubernetes data, it comes from the container's name, or from the pod's name without its random ending. Data that belongs to no component is dropped.
- **Stores forget quickly.** Nothing outlives the cluster.

| Store | Where to look | Names |
|---|---|---|
| Prometheus | `prometheus.telemetry:9090` | Dots become underscores and units are added: `http_server_request_duration_seconds_bucket`, `k8s_container_restarts`, `container_cpu_cfs_throttled_periods_total` |
| Loki | `loki.telemetry:3100` | The label is `service_name`. `trace_id`, `event` (the log template's ID) and all fields are structured metadata. Pod events have `k8s_event_reason`. |
| Jaeger | `jaeger.telemetry:16686` | `/api/traces/{id}`, `/api/v3/services` and `/api/v3/operations`. The older `/api/services` is gone. |

### Objectives and alerts

`lab/deploy/objectives.yaml` holds the objectives, and `make lab-rules` generates the Prometheus rules from it. A test fails when they are stale.

The alerts use burn rates over two windows, as in Google's SRE workbook, but much shorter: 2 minutes and 30 seconds for a page, 5 minutes and 1 minute for a ticket. **They are more nervous than real ones would be.** Only 5xx answers count as failures. A declined payment is a correct answer.

### Load

k6 makes about 20 requests a second: 60% of visits browse, 25% fill a basket and 15% order. A day passes in 15 minutes. Every choice comes from a seed and the visit's number, so two runs differ only in cart and order IDs and in timing.

**The stock lasts.** At 0.78 orders a second, the first product sells out after about 15 hours, and half of them after about 326 hours. `make lab-traffic` works this out from the seeded stock.

### Change log

`lab/deploy/changes.py` makes every deploy, config and flag change, and also the first installation. Each record has an ID, time, kind, target, actor role, summary and a diff of at most 4,000 characters.

- **Records are read-only config maps** in the `changes` namespace. They need nothing from the shop.
- **The record comes first, then the change.** If the change fails, the record is taken back. If the tool dies in between, there is one record too many, never one too few.
- **No secret gets in.** The tool refuses Secrets and settings that look like one, and masks what is left.

### The workflow

`lab.yml` runs on pull requests that touch `lab/`, weekly and by hand. It has no secrets. The six minutes start with the job's first step. All smoke checks run, even when one fails. The alert test and the image scan also run after a failure, so one run shows every problem. After a failure, the log shows pod states, events and the last lines of unhealthy pods and of all telemetry pods. GitHub ignores any workflow commands in those logs, because pod logs are untrusted.

## Alternatives rejected

- **Calico:** more images and a slower start, for something that kind already does.
- **Separate exporters for Postgres, Redis and Kubernetes:** four more programs to pin and update.
- **Helm or an operator:** plain manifests are easier to read and to check.
- **The change log in Postgres:** it would be gone exactly when it is needed.

## Known limits

- **CI hasn't passed yet.** The first run passed 9 of 11 smoke checks: 94 s to a healthy shop, 1.9 GB of memory, 3.7 GB of images. Pod metrics and pod events were missing, because the Collector had no permission in the shop's namespace: Kustomize had moved its Role into another one. The alert test and the image scan haven't run in CI yet.
- **A laptop with Docker should work, but this is untested.** It needs Linux x86_64.
- **LAB-02:** memory is measured during the smoke test, not during the start.
- **LAB-04 is partly met:** the log exists, but the agent has no way to query it yet. Somebody with cluster access can also change the shop without the tool.
- **LAB-06:** without any traffic at the gateway there is no data, so no alert fires when the gateway itself is down.
- **LAB-13 is partly met:** the cluster is checked, but no bundle exists yet.
- **SEC-26 doesn't apply yet.** The lab has no secret to protect. That changes when the agent gets an LLM key.
- **Traffic in the cluster isn't encrypted,** and the Collector doesn't verify the kubelet's certificate.
- **After a new version of the shop, run `make lab-down` first.** Kubernetes can't change the job that sets up the database.
