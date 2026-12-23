# lab/deploy

- **Purpose:** the temporary Kubernetes cluster: manifests, telemetry, load, alerts, the change tool and the smoke test.
- **May depend on:** images built from `lab/services`, and separate low-privilege accounts for agent and executor.
- **Must never contain:** secrets, images not pinned by digest, or names that reveal an incident's cause.

[This record](../../docs/adr/0008-kubernetes-lab.md) explains the design and lists what hasn't been tried yet.

## Commands

GitHub Actions runs the lab. A Linux laptop with Docker should work too, but **that is untested**.

```sh
make bootstrap-lab   # install only the lab's tools
make lab-up          # start everything and wait until the shop is under load
make lab-status      # pods, alerts and the request rate
make lab-smoke       # check it from the outside; this stops and restarts parts of it
make lab-diagnose    # events and logs of unhealthy pods
make lab-down        # delete the cluster
```

Make changes only with the change tool, so that they are recorded:

```sh
make lab-change                                              # show the change log
make lab-change ARGS="scale payment-provider 0"
make lab-change ARGS="flag payment_fallback on"
make lab-change ARGS="config catalog SHOP_CACHE_TTL_S=30"
make lab-change ARGS="deploy catalog 0.1.1"                  # the image must be in the cluster
```

## Files

| File | Content |
|---|---|
| `kind.yaml` | The cluster |
| `manifests/` | One Kustomize folder for each part |
| `objectives.yaml` | The objectives. After a change, run `make lab-rules`. |
| `rules_test.yaml` | What the alerts do. `make lab-rules-test` needs Docker. |
| `manifests/traffic/traffic.json` | The load. After a change, run `make lab-traffic` to see how long the stock lasts. |
| `cluster.py`, `changes.py`, `smoke.py` | The commands above |
