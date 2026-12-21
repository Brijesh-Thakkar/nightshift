UV := .tools/bin/uv
RUN := $(UV) run --locked

export UV_PYTHON_INSTALL_DIR := $(CURDIR)/.tools/python
export UV_CACHE_DIR := $(CURDIR)/.cache/uv
export UV_PYTHON_PREFERENCE := only-managed
export UV_PYTHON_DOWNLOADS := never

.PHONY: require-uv
require-uv:
	@test -x $(UV) || { \
		echo "uv is missing. Put uv 0.14.0 at $(UV), then try again. Nothing was downloaded." >&2; \
		exit 1; \
	}

.PHONY: setup
setup: require-uv
	$(UV) sync --locked

.PHONY: fmt
fmt: require-uv
	$(RUN) ruff format .

.PHONY: lint
lint: require-uv
	$(RUN) ruff check .

.PHONY: types
types: require-uv
	$(RUN) mypy

.PHONY: imports
imports: require-uv
	$(RUN) lint-imports

.PHONY: test
test: require-uv
	$(RUN) pytest

.PHONY: fmt-check
fmt-check: require-uv
	$(RUN) ruff format --check .

.PHONY: check
check: lint fmt-check types imports test

.PHONY: require-scanners
require-scanners:
	@for tool in gitleaks actionlint osv-scanner; do \
		test -x .tools/bin/$$tool || { \
			echo "$$tool is missing at .tools/bin/$$tool. Nothing was scanned." >&2; \
			exit 1; \
		}; \
	done

.PHONY: secrets
secrets: require-scanners
	.tools/bin/gitleaks git --redact --no-banner
