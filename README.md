# NightShift

NightShift is planned as an on-call AI engineer that investigates outages in a microservices app, finds the root cause and shows the evidence. It will propose a fix from a fixed list, and a human must approve before anything runs.

**Status:** Phase 0. One page with live status runs locally, behind an edge Worker that signs each request to a small API. The agent doesn't exist yet.

The full plan is in [docs/PRD.md](docs/PRD.md).

## Development setup

You need Linux x86_64 with `make`, `git`, `curl` and `tar`. In a fresh clone, run:

```sh
make bootstrap                          # download the pinned tools and Python into .tools
make setup                              # install the locked Python and npm packages
git config core.hooksPath .githooks     # scan every commit for secrets
```

Then check your work:

```sh
make check   # lint, format check, types, import boundaries, build and tests
make scan    # secrets, workflows and known vulnerabilities
```

To run the whole site on your machine:

```sh
make dev   # Postgres, the API and the Worker together
```

Open <http://127.0.0.1:8787>. Ctrl+C stops everything and deletes the database.

The API itself listens on `127.0.0.1:8000`, but it refuses requests that the Worker did not sign.

To report a security problem, see [SECURITY.md](SECURITY.md).
