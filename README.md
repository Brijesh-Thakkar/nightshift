# NightShift

NightShift is planned as an on-call AI engineer that investigates outages in a microservices app, finds the root cause and shows the evidence. It will propose a fix from a fixed list, and a human must approve before anything runs.

**Status:** Phase 0. A small API with health and status routes runs locally. The agent doesn't exist yet.

The full plan is in [docs/PRD.md](docs/PRD.md).

## Development setup

You need Linux x86_64 with `make`, `git`, `curl` and `tar`. In a fresh clone, run:

```sh
make bootstrap                          # download the pinned tools and Python into .tools
make setup                              # install the locked packages into .venv
git config core.hooksPath .githooks     # scan every commit for secrets
```

Then check your work:

```sh
make check   # lint, format check, types, import boundaries and tests
make scan    # secrets, workflows and known vulnerabilities
```

To run the API on your machine:

```sh
make dev-api   # serve http://127.0.0.1:8000 with a throwaway Postgres
```

Open <http://127.0.0.1:8000/api/v1/status> to see it work. Ctrl+C stops the API and deletes the database.

To report a security problem, see [SECURITY.md](SECURITY.md).
