# The agent worker's image (SEC-21). Build it from the repository root:
#   docker build --file apps/worker/Dockerfile --build-arg GIT_COMMIT=<commit> .
# scripts/check_image.sh checks the result.

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /src
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON=/usr/local/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1
COPY pyproject.toml uv.lock ./
COPY apps/worker/pyproject.toml apps/worker/
COPY packages/core/pyproject.toml packages/core/
COPY packages/telemetry/pyproject.toml packages/telemetry/
COPY packages/agent/pyproject.toml packages/agent/
COPY packages/runs/pyproject.toml packages/runs/
# uv checks every package against its hash in uv.lock. --locked can't be used,
# because it needs the manifests of all workspace members. CI checks the lock itself.
RUN uv sync --frozen --no-dev --package nightshift-worker --no-install-workspace
COPY packages/core/src packages/core/src
COPY packages/telemetry/src packages/telemetry/src
COPY packages/agent/src packages/agent/src
COPY packages/runs/src packages/runs/src
COPY apps/worker/src apps/worker/src
RUN uv sync --frozen --no-dev --package nightshift-worker --no-editable

FROM python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS runtime
RUN rm -rf /usr/local/bin/pip* \
    /usr/local/lib/python3.15/site-packages/pip* \
    /usr/local/lib/python3.15/ensurepip
COPY --from=build /app/.venv /app/.venv
# psycopg[binary] has its own OpenSSL, which looks for certificates in a folder that
# doesn't exist. Without SSL_CERT_FILE, sslrootcert=system refuses every server.
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
ARG GIT_COMMIT
ENV NIGHTSHIFT_GIT_COMMIT=$GIT_COMMIT
LABEL org.opencontainers.image.revision=$GIT_COMMIT
USER 10001:10001
CMD ["/app/.venv/bin/python", "-m", "nightshift_worker"]
