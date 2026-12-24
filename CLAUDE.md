# CLAUDE.md

`docs/PRD.md` is the source of truth and is read-only. Refer to its requirement IDs, such as SEC-07.

## Scope

- Work only inside this repository folder. Never read, create, edit, move or delete anything outside it, including home-directory dotfiles and global git config.
- Don't change `.claude/settings.json` or `docs/PRD.md`.
- If something is blocked by the sandbox or permissions, don't work around it. Stop and tell the user what was blocked.
- Install nothing. Don't run `git push` or `gh`, and don't add a remote.
- Unix socket filtering is off in the sandbox. Never connect to the Docker socket or any other local control socket unless a prompt explicitly allows it.

## Layout

This is the planned tree from PRD section 4.5. Some files in it do not exist yet.

```text
nightshift/
  CLAUDE.md  README.md  SECURITY.md  LICENSE
  docs/            PRD.md  threat-model.md  adr/  learning/  runbooks/
  apps/
    api/           FastAPI control plane
    worker/        agent worker entry point
    edge/          Cloudflare Worker
    web/           React app
    executor/      the only code that can change the lab
  packages/
    core/          shared schemas, IDs, canonical JSON, policy engine
    telemetry/     backends, tools, sanitizer
    agent/         loop, ledger, verifier, LLM gateway, prompts/
    evals/         scoring, baselines, statistics, red team
    runs/          what the API and the worker share about a run
  lab/
    services/      the seven services and the payment provider stub
    deploy/        manifests
    faults/        fault definitions and injector
    recorder/      bundle writer and validity checks
  infra/           OpenTofu
  results/         committed evaluation results with metadata
  .github/workflows/
```

Additions to the PRD tree: `tests/` holds repository-wide checks, and `packages/runs` what both services share (ADR 0012).

Each directory's `README.md` states what it may depend on. `packages/agent` must not import `apps/executor` or `lab/faults`.

`lab/services` must stay neutral, as in a real shop: no word there may reveal that a problem was made on purpose (LAB-13). A test checks it.

## Commands

Only commands that work today are listed. Add a command when it starts working.

- `make bootstrap`: install the pinned tools and Python into `.tools`. It downloads only what is missing, and needs access to GitHub.
- `make setup`: install the locked Python packages into `.venv` and the npm packages into `node_modules`. It needs access to PyPI and the npm registry.
- `make fmt`: format the Python and TypeScript code
- `make lint`: run ruff and ESLint
- `make types`: run mypy and tsc in strict mode
- `make imports`: check the import boundaries
- `make build`: build the page into `apps/web/dist`
- `make test`: build the page, then run the Python, web and Worker tests. It fails below 85% coverage of `core`, `telemetry` or `agent`, or below 100% of the sanitizer, the budget and the verifier.
- `make infra-check`: check the format of `infra/`, validate it and run its tests with a fake provider. The first run downloads the Google provider from `registry.opentofu.org` and `github.com`.
- `make check`: run lint, format check, types, imports, infra-check, build and tests, stopping at the first failure
- `make secrets`: scan the full git history for secrets
- `make workflows`: check the GitHub workflows with actionlint and zizmor
- `make vulns`: check `uv.lock` and `package-lock.json` for known vulnerabilities. It needs `api.osv.dev` and `registry.npmjs.org`. Trust the exit code, not the printed count.
- `make scan`: run secrets, workflows and vulns
- `make dev`: run the whole site on `127.0.0.1:8787`, with the API on port 8000, the agent worker on 8001, a stand-in for Turnstile on 8002 and a throwaway Postgres. A visitor can run a made-up incident, which a script answers in place of a model. Ctrl+C stops everything and deletes the data.
- `make dev-api`: run only the API and Postgres. Nothing signs requests to it, so only `/healthz` and `/health` answer.
- `make schemas`: regenerate `packages/core/schemas` after changing a schema
- `make eval-baselines`: run B1 and B2 on `bundles/dev`, or on validation with `SPLIT=validation`. It stops with an error while no incidents are recorded.
- `make eval-agent`: run NightShift, its two ablations, B3 and B4 on `bundles/dev`. It calls a real API, so only the user runs it. On Gemini's free tier it costs nothing, but it uses up the requests of the public demo. `RPM` and `TPM` are the provider's limits per minute, `MAX_USD=1` limits the whole command at list prices, and `SEEDS`, `SYSTEM`, `SPLIT` and `SESSION` are optional. It stops with an error without a key in the environment or without incidents.
- `make eval-report`: print the report of all files in `results/runs`. It stops with an error while there are none.
- `make benchmarks`: rebuild the numbers of the public API from `results/runs`. Run it after adding a results file.
- `make release-files RELEASE=bundles-1`: copy the chosen incidents into `dist/` for a GitHub release and pin their hashes. It uploads nothing, and stops with an error while no incident is chosen.
- `make export-run SITE=https://... RUN_ID=run_...`: save a finished run of the public site as files that the page plays without a backend
- `make shop`: run the lab's shop: eight processes, a throwaway Postgres and a Redis stand-in. The gateway is on `127.0.0.1:8100` and the others on the next seven ports. Ctrl+C stops everything and deletes the data.
- `make lab-rules`: regenerate the alert rules after changing `lab/deploy/objectives.yaml`
- `make lab-traffic`: regenerate the load's catalogue and print how long the stock lasts
- `make log-templates`: regenerate `lab/services/log_templates.json` and the sanitizer's copy after changing a log call in the shop
- `make lab-plan SPLIT=dev SEED=1 COUNT=3`: list the numbers that the record workflow would run. This one needs no Docker.
- `make lab-replay RAW=bundles/raw/123-0.zip`: repeat the export and the checks of a sample or pilot recording that failed, on the raw answers of the stores. This one needs no Docker.
- `make openapi`: regenerate `apps/api/openapi.json` and the page's types after changing a route or schema

These need Docker, so never run them in the sandbox. The lab workflow runs them in CI. On a laptop they are untested.

- `make bootstrap-lab`: install only the lab's tools. This one needs no Docker, only GitHub.
- `make lab-up`, `make lab-status` and `make lab-down`: start, show and delete the temporary cluster
- `make lab-smoke`: check the running lab. `make lab-diagnose` prints events and logs of unhealthy pods.
- `make lab-change ARGS="..."`: change the running shop and record it. Without `ARGS` it shows the change log.
- `make lab-rules-test`: test the alerts with the pinned Prometheus image
- `make lab-record SPLIT=pilot SEED=1 NUMBER=0`: record one incident on the running lab into `recorded/`. `make lab-report` counts the rejected ones.

These touch production. Never run them, and never run `gcloud`, or `tofu plan` or `tofu apply` against real state. The user does that by hand with `docs/runbooks/`.

- `make prod-db`, `make prod-migrate` and `make prod-edge-key`: set up the database, migrate it, and store a new signing key
- `make prod-llm-key` and `make prod-incidents`: store the LLM key, and load the chosen incidents with their answers
- `make prod-llm-off` and `make prod-llm-on`: stop all calls to a model within 10 seconds, or allow them
- `make deploy`: only the deploy workflow runs this

This one needs `gh`, so only the user runs it:

- `make bundles-get RUN_ID=...`: download the incidents of a run of the record workflow into `bundles/`, and check every hash

The other commands use only the tools in `.tools`, `.venv` and `node_modules`. Only `make bootstrap` and `make setup` install those.

Run npm through `make`, or through `scripts/npm` with the variables the Makefile exports. Plain `npm`, `npx` and `wrangler` write to the home directory. Never run `wrangler login`, `wrangler deploy` or `wrangler secret`.

`git status` in the sandbox lists placeholder files that aren't part of the repository, such as `.bashrc`, `.mcp.json` and `.claude/agents`. Never stage, delete or ignore them.

## Coding rules

- Write the test first and see it fail for the expected reason.
- Use strict types.
- Use strict schemas at every boundary.
- Look up current stable versions and official docs before adding a dependency.
- Pin exact versions in lock files.
- Cite the paper in the docstring of a module that implements its finding.
- Never weaken a security control to make a test pass.
- Never invent results.

## Commit rules

- Commit after every smallest complete change: one file, or one section of a longer file. Never batch unrelated changes.
- Stage explicit paths only. Never use `git add .` or `git add -A`.
- Run `git diff --cached` before each commit.
- Use Conventional Commits, imperative, under 72 characters.
- No AI co-author trailers. Never amend, squash, rebase or force anything.
- Never use `--no-verify`. If the pre-commit hook blocks a commit, stop and tell the user.
- Once the repository is on GitHub, every change goes through a branch and a pull request. Merge with a merge commit so the small commits survive.
- If git has no `user.name` or `user.email`, stop and ask the user. Don't set them.

## Non-negotiables

1. The agent never gets a shell, `kubectl`, raw SQL, or a general HTTP tool.
2. The agent process holds no credential that can change anything.
3. Every state-changing action comes from a fixed list, passes a policy check in code, and needs a human approval tied to that exact action.
4. All telemetry is treated as attacker-controlled text.
5. No long-lived cloud keys in GitHub. Use OIDC.
6. No secret in the repository, in logs, in prompts or in recorded incidents.
7. The public demo can't execute anything, and visitors can't send free text to the model.
8. Every LLM run has hard limits on turns, tokens, time and money.
9. Baselines and the scoring code exist before the agent does.
10. Test incidents are never used for tuning.
