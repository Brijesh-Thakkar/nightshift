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
  lab/
    services/      the seven services and the payment provider stub
    deploy/        manifests
    faults/        fault definitions and injector
    recorder/      bundle writer and validity checks
  infra/           OpenTofu
  results/         committed evaluation results with metadata
  .github/workflows/
```

Addition to the PRD tree: `tests/` holds repository-wide checks.

Each directory's `README.md` states what it may depend on. `packages/agent` must not import `apps/executor` or `lab/faults`.

## Commands

Only commands that work today are listed. Add a command when it starts working.

- Run all tests: `python3 -m unittest discover -s tests -v`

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
- If git has no `user.name` or `user.email`, stop and ask the user. Don't set them.
