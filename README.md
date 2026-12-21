# NightShift

NightShift is planned as an on-call AI engineer that investigates outages in a microservices app, finds the root cause and shows the evidence. It will propose a fix from a fixed list, and a human must approve before anything runs.

**Status:** Phase 0, nothing works yet.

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

To report a security problem, see [SECURITY.md](SECURITY.md).
