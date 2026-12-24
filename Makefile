UV := .tools/bin/uv
RUN := $(UV) run --locked
NPM := scripts/npm
TOFU := .tools/bin/tofu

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

# The same for OpenTofu, which also leaves out any personal settings file.
export TF_DATA_DIR := $(CURDIR)/.cache/tofu/data
export TF_PLUGIN_CACHE_DIR := $(CURDIR)/.cache/tofu/plugins
export TF_CLI_CONFIG_FILE := /dev/null
export CHECKPOINT_DISABLE := 1

.PHONY: require-uv
require-uv:
	@test -x $(UV) || { \
		echo "uv is missing at $(UV). Run 'make bootstrap' first." >&2; \
		exit 1; \
	}

.PHONY: bootstrap
bootstrap:
	scripts/bootstrap.sh

# Only what the lab's commands need. Docker has to be there already.
.PHONY: bootstrap-lab
bootstrap-lab:
	scripts/bootstrap.sh lab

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

# Every branch of the code between raw telemetry and the tools (PRD section 14).
TELEMETRY := packages/telemetry/src/nightshift_telemetry
SANITIZER := $(TELEMETRY)/sanitizer.py,$(TELEMETRY)/safe.py,$(TELEMETRY)/redaction.py,$(TELEMETRY)/schema.py
AGENT := packages/agent/src/nightshift_agent
AGENT_CHECKS := $(AGENT)/budget.py,$(AGENT)/verifier.py

.PHONY: test
test: require-uv build
	$(RUN) coverage run -m pytest
	$(RUN) coverage report --include='packages/core/*' --fail-under=85
	$(RUN) coverage report --include='packages/telemetry/*' --fail-under=85
	$(RUN) coverage report --include='packages/agent/*' --fail-under=85
	$(RUN) coverage report --include='$(SANITIZER)' --fail-under=100
	$(RUN) coverage report --include='$(AGENT_CHECKS)' --fail-under=100
	$(NPM) run test --workspaces

.PHONY: fmt-check
fmt-check: require-uv
	$(RUN) ruff format --check .
	$(NPM) run format:check

# These never read or write real state, and need no Google account.
.PHONY: infra-check
infra-check:
	@test -x $(TOFU) || { \
		echo "OpenTofu is missing at $(TOFU). Run 'make bootstrap' first." >&2; \
		exit 1; \
	}
	@mkdir -p $(TF_PLUGIN_CACHE_DIR)
	$(TOFU) -chdir=infra fmt -check -recursive
	$(TOFU) -chdir=infra init -backend=false -lockfile=readonly -input=false
	$(TOFU) -chdir=infra validate
	$(TOFU) -chdir=infra test

.PHONY: check
check: lint fmt-check types imports infra-check test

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

.PHONY: schemas
schemas: require-uv
	$(RUN) python scripts/export_schemas.py

# The incidents come from bundles/, which git ignores. The test split needs a flag that
# is left out here on purpose. See docs/adr/0007-evaluation.md.
SPLIT ?= dev
.PHONY: eval-baselines
eval-baselines: require-uv
	$(RUN) python -m nightshift_evals run --split $(SPLIT)

# This calls a real model. On Gemini's free tier it costs nothing, but it uses the same
# requests of the day as the public demo. MAX_USD counts list prices, and it refuses to
# start if the runs could cost more. RPM and TPM are the provider's limits per minute.
SEEDS ?= 1
MAX_USD ?= 1
RPM ?= 10
TPM ?= 200000
EVAL_OPTIONS = --requests-per-minute $(RPM) --tokens-per-minute $(TPM) $(if $(SYSTEM),--system $(SYSTEM)) $(if $(SESSION),--session $(SESSION))
.PHONY: eval-agent
eval-agent: require-uv
	@$(RUN) python -m nightshift_evals run-agent --split $(SPLIT) --seeds $(SEEDS) --max-usd $(MAX_USD) $(EVAL_OPTIONS)

.PHONY: eval-report
eval-report: require-uv
	@$(RUN) python -m nightshift_evals report

.PHONY: dev-api
dev-api: require-uv
	$(RUN) python scripts/dev_api.py

.PHONY: build
build:
	$(NPM) run build --workspace apps/web

.PHONY: dev
dev: require-uv build
	PYTHONPATH=tests $(RUN) python scripts/dev.py

.PHONY: shop
shop: require-uv
	$(RUN) python scripts/shop.py

.PHONY: log-templates
log-templates: require-uv
	$(RUN) python scripts/export_log_templates.py

# The lab: a temporary Kubernetes cluster in Docker. Only GitHub Actions runs it so far.
# These install two packages instead of everything, because the lab's start is timed.
LAB := PYTHONPATH=scripts $(RUN) --only-group lab python lab/deploy
PROMETHEUS = $(shell sed -n 's/^ *image: //p' lab/deploy/manifests/telemetry/prometheus.yaml)

.PHONY: lab-up
lab-up: require-uv
	@$(LAB)/cluster.py up

.PHONY: lab-status
lab-status: require-uv
	@$(LAB)/cluster.py status

.PHONY: lab-smoke
lab-smoke: require-uv
	@$(LAB)/smoke.py

.PHONY: lab-diagnose
lab-diagnose: require-uv
	@$(LAB)/cluster.py diagnose

.PHONY: lab-down
lab-down: require-uv
	@$(LAB)/cluster.py down

# Example: make lab-change ARGS="scale payment-provider 0"
ARGS ?= list
.PHONY: lab-change
lab-change: require-uv
	@$(LAB)/changes.py $(ARGS)

.PHONY: lab-rules
lab-rules: require-uv
	$(RUN) python lab/deploy/objectives.py

.PHONY: lab-rules-test
lab-rules-test:
	docker run --rm --network=none --tmpfs=/tmp --volume "$(CURDIR)/lab/deploy:/lab:ro" \
		--workdir /lab --entrypoint promtool $(PROMETHEUS) test rules rules_test.yaml

.PHONY: lab-traffic
lab-traffic: require-uv
	$(RUN) python lab/deploy/traffic.py

# Recording incidents. The record workflow sets these from its inputs, and they reach the
# shell only as environment variables, so that no text of a visitor becomes a command.
RECORD := PYTHONPATH=scripts:lab/deploy:lab/faults $(RUN) python lab/faults/incident.py
SEED ?= 1
COUNT ?= 0
NUMBERS ?=
NUMBER ?= 0
export SPLIT SEED COUNT NUMBERS NUMBER
.PHONY: lab-plan
lab-plan: require-uv
	@$(RECORD) plan --split "$$SPLIT" --seed "$$SEED" --count "$$COUNT" --numbers "$$NUMBERS"

.PHONY: lab-record
lab-record: require-uv
	@$(RECORD) record --split "$$SPLIT" --seed "$$SEED" --number "$$NUMBER" --out recorded

.PHONY: lab-report
lab-report: require-uv
	@$(RECORD) report --split "$$SPLIT" --seed "$$SEED" --numbers "$$NUMBERS" --out recorded

# Repeat the export and the checks of a trial recording that failed. It needs no cluster.
RAW ?=
export RAW
.PHONY: lab-replay
lab-replay: require-uv
	@test -n "$$RAW" || { echo "Give the file: make lab-replay RAW=bundles/raw/123-0.zip" >&2; exit 1; }
	@$(RECORD) replay --raw "$$RAW" --out recorded/replay

# Download the incidents of one run of the record workflow, and check every hash.
.PHONY: bundles-get
bundles-get: require-uv
	@test -n "$(RUN_ID)" || { echo "Give the run: make bundles-get RUN_ID=123" >&2; exit 1; }
	@$(RUN) python scripts/bundles_get.py "$(RUN_ID)"

# Only the deploy workflow can run this. It needs GitHub's sign-in token.
.PHONY: deploy
deploy: require-uv
	$(UV) run --no-project python scripts/deploy.py

# These change production. A person runs them in Cloud Shell, and each one asks first.
# docs/runbooks/go-live.md has the steps.
.PHONY: prod-db
prod-db: require-uv
	@$(RUN) python scripts/prod_db.py setup

.PHONY: prod-migrate
prod-migrate: require-uv
	@$(RUN) python scripts/prod_db.py migrate

.PHONY: prod-edge-key
prod-edge-key: require-uv
	@$(RUN) python scripts/prod_db.py edge-key

.PHONY: prod-llm-key
prod-llm-key: require-uv
	@$(RUN) python scripts/prod_db.py llm-key

.PHONY: prod-incidents
prod-incidents: require-uv
	@$(RUN) python scripts/prod_db.py incidents

.PHONY: prod-llm-off
prod-llm-off: require-uv
	@$(RUN) python scripts/prod_db.py llm-off

.PHONY: prod-llm-on
prod-llm-on: require-uv
	@$(RUN) python scripts/prod_db.py llm-on

# This only copies files into dist/. A person uploads them.
.PHONY: release-files
release-files: require-uv
	@$(RUN) python scripts/showcase.py "$(RELEASE)"

.PHONY: benchmarks
benchmarks: require-uv
	@$(RUN) python scripts/benchmarks.py

# It reads the public site, as any visitor could.
.PHONY: export-run
export-run: require-uv
	@$(RUN) python scripts/export_run.py "$(SITE)" "$(RUN_ID)"
