# 0002: Supply chain controls

**Status:** accepted, 22 December 2026

## Context

SEC-10 asks for secret scanning before commit and in CI. SEC-25 asks for pinned actions, minimal permissions and workflow scanning. SEC-27 asks for hashed lock files and a 7-day delay on updates, except for security fixes. The same checks should run on a laptop and in CI.

None of the three is complete. They need the repository on GitHub, with push protection on and the workflows and Dependabot seen working.

## Decision

- **One entry point:** CI runs `make bootstrap`, `make setup`, then `make check` or `make scan`. A failure in CI can be reproduced locally with the same command.
- **Pinned tools:** `scripts/bootstrap.sh` downloads exact versions over https and checks each SHA-256 before moving the file into `.tools`. uv checks Python against the list built into the pinned uv.
- **Secrets:** gitleaks scans staged changes in a pre-commit hook and the full history in CI. A missing gitleaks blocks the commit.
- **Workflows:** `actions/checkout` is the only action, pinned to a commit SHA. Permissions start empty, and each job asks only for `contents: read`. actionlint, zizmor and `tests/test_workflow_security.py` check this.
- **Vulnerabilities:** osv-scanner checks `uv.lock` on every pull request and weekly. Any non-zero exit fails, because it can print "0 vulnerabilities" when its database was unreachable.
- **Updates:** Dependabot opens weekly pull requests after a 7-day cooldown.

## Alternatives rejected

- **Ready-made actions for each tool:** less to write, but each one is more third-party code in CI and would not run the same way locally.
- **The pre-commit framework:** convenient, but it adds a dependency and its own downloads for a single hook.
- **Tools from the system package manager:** simpler, but versions differ between machines and the runner.
- **Version tags instead of commit SHAs:** easier to read, but a tag can be moved to different code.
- **Renovate:** more flexible, but it is another app with access to the repository. Dependabot is built into GitHub.

## Known limits

- The hook works only after `git config core.hooksPath .githooks`, and `--no-verify` skips it. CI is the backstop, but by then a pushed secret has leaked and must be rotated.
- gitleaks matches known patterns and random-looking strings, so it can miss a secret. A `gitleaks:allow` comment also silences it, so watch for one in review.
- A SHA-256 proves that a file hasn't changed since it was pinned. It doesn't prove that the original release was safe.
- Dependabot doesn't update the tools pinned in `scripts/bootstrap.sh`, and osv-scanner doesn't check them. Someone has to do that by hand.
- `exclude-newer` in `pyproject.toml` also delays security fixes by 7 days. An urgent fix needs a reviewed exception for that package.
- Dependabot has not been tested with this project's `required-version` and `exclude-newer` settings.
- osv-scanner reports only published vulnerabilities, so a newly hijacked package can pass.
- `tests/test_workflow_security.py` reads lines, not YAML. It fails on styles it can't read, but zizmor and actionlint are the real parsers.
- Trivy, CodeQL and Semgrep from PRD section 9.6 are not set up yet.
