# NightShift

NightShift is planned as an on-call AI engineer that investigates outages in a microservices app, finds the root cause and shows the evidence. It will propose a fix from a fixed list, and a human must approve before anything runs.

**Status:** Phase 0, nothing works yet.

The full plan is in [docs/PRD.md](docs/PRD.md).

## Development setup

You need `make`, `git`, uv 0.14.0 at `.tools/bin/uv`, and Python 3.15.3 installed by uv in `.tools/python`. The Makefile uses only these copies and doesn't download them.

```sh
make setup   # install the locked packages into .venv
make check   # lint, format check, types, import boundaries and tests
```
