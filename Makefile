UV := .tools/bin/uv
RUN := $(UV) run --locked
NPM := scripts/npm

export UV_PYTHON_INSTALL_DIR := $(CURDIR)/.tools/python
export UV_CACHE_DIR := $(CURDIR)/.cache/uv
export UV_PYTHON_PREFERENCE := only-managed
export UV_PYTHON_DOWNLOADS := never

# npm, wrangler and vitest write to the home directory without these.
export npm_config_cache := $(CURDIR)/.cache/npm
export npm_config_userconfig := $(CURDIR)/.cache/npmrc
export XDG_CONFIG_HOME := $(CURDIR)/.cache/xdg/config
export XDG_DATA_HOME := $(CURDIR)/.cache/xdg/data
export XDG_CACHE_HOME := $(CURDIR)/.cache/xdg/cache
export WRANGLER_LOG_PATH := $(CURDIR)/.cache/wrangler-logs
export WRANGLER_SEND_METRICS := false
export CLOUDFLARE_CF_FETCH_ENABLED := false

.PHONY: require-uv
require-uv:
	@test -x $(UV) || { \
		echo "uv is missing at $(UV). Run 'make bootstrap' first." >&2; \
		exit 1; \
	}

.PHONY: bootstrap
bootstrap:
	scripts/bootstrap.sh

.PHONY: setup
setup: require-uv
	$(UV) sync --locked
	$(NPM) ci

.PHONY: fmt
fmt: require-uv
	$(RUN) ruff format .
	$(NPM) run format

# The Workers runtime types are large and generated, so they are not committed.
.PHONY: worker-types
worker-types:
	$(NPM) run generate --workspace apps/edge

.PHONY: lint
lint: require-uv worker-types
	$(RUN) ruff check .
	$(NPM) run lint

.PHONY: types
types: require-uv worker-types
	$(RUN) mypy
	$(NPM) run types

.PHONY: imports
imports: require-uv
	$(RUN) lint-imports

.PHONY: test
test: require-uv build
	$(RUN) pytest
	$(NPM) run test --workspaces

.PHONY: fmt-check
fmt-check: require-uv
	$(RUN) ruff format --check .
	$(NPM) run format:check

.PHONY: check
check: lint fmt-check types imports test

.PHONY: require-scanners
require-scanners:
	@for tool in gitleaks actionlint osv-scanner; do \
		test -x .tools/bin/$$tool || { \
			echo "$$tool is missing at .tools/bin/$$tool. Run 'make bootstrap' first." >&2; \
			exit 1; \
		}; \
	done

.PHONY: secrets
secrets: require-scanners
	.tools/bin/gitleaks git --redact --no-banner

.PHONY: workflows
workflows: require-scanners require-uv
	.tools/bin/actionlint
	$(RUN) zizmor --offline --persona=pedantic .github

# Trust the exit code only: the report can say "0 vulnerabilities" when the
# database was unreachable.
.PHONY: vulns
vulns: require-scanners
	.tools/bin/osv-scanner scan source --lockfile uv.lock --lockfile package-lock.json
	$(NPM) audit --audit-level=high

.PHONY: scan
scan: secrets workflows vulns

.PHONY: openapi
openapi: require-uv
	$(RUN) python scripts/export_openapi.py
	$(NPM) run generate --workspace apps/web

.PHONY: dev-api
dev-api: require-uv
	$(RUN) python scripts/dev_api.py

.PHONY: build
build:
	$(NPM) run build --workspace apps/web

.PHONY: dev
dev: require-uv build
	$(RUN) python scripts/dev.py
