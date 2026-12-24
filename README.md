# NightShift

NightShift is planned as an on-call AI engineer that investigates outages in a microservices app, finds the root cause and shows the evidence. It will propose a fix from a fixed list, and a human must approve before anything runs.

**Status:** Phase 1 has started. One page with live status runs locally, behind an edge Worker that signs each request to a small API. Its backend can run an investigation from end to end with a made-up incident and a script in place of a model. The code to deploy it is ready, but this part isn't online yet. The small shop that the agent will investigate runs locally. A temporary Kubernetes lab for it is built, and GitHub Actions has yet to run it. The agent exists, but no real model has ever been called and there is no result.

The full plan is in [docs/PRD.md](docs/PRD.md).

## Development setup

You need Linux x86_64 with `make`, `git`, `curl`, `tar` and `openssl`. In a fresh clone, run:

```sh
make bootstrap                          # download the pinned tools and Python into .tools
make setup                              # install the locked Python and npm packages
git config core.hooksPath .githooks     # scan every commit for secrets
```

Then check your work:

```sh
make check   # lint, format check, types, import boundaries, infrastructure, build and tests
make scan    # secrets, workflows and known vulnerabilities
```

To run the whole site on your machine:

```sh
make dev   # Postgres, the API, the edge and the agent worker together
```

Open <http://127.0.0.1:8787>. Ctrl+C stops everything and deletes the database.

The API itself listens on `127.0.0.1:8000`, but it refuses requests that the Worker did not sign.

To run the shop that the agent will investigate:

```sh
make shop   # seven services and a payment provider
```

Open <http://127.0.0.1:8100/api/products?q=rice>. Ctrl+C stops it. [lab/services](lab/services/README.md) describes the services, and [this record](docs/adr/0006-lab-shop.md) explains the design.

[lab/deploy](lab/deploy/README.md) runs the same shop on a temporary Kubernetes cluster, with telemetry, load, alerts and a change log. It is made for GitHub Actions and needs Docker.

## Deployment

The API runs on Google Cloud Run, the database on Neon, and the page on Cloudflare. A deploy needs an approval and uses no stored cloud key.

- [Go live for the first time](docs/runbooks/go-live.md)
- [Run the public demo, and switch it off](docs/runbooks/public-runs.md)
- [Rotate secrets](docs/runbooks/rotate-secrets.md)
- [Roll back](docs/runbooks/rollback.md)
- [Why it works this way](docs/adr/0005-deployment.md)

## Security

To report a security problem, see [SECURITY.md](SECURITY.md).
