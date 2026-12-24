# One image for all shop services (SEC-21). Build it from the repository root:
#   docker build --file lab/services/Dockerfile .
# The argument picks the service, as in `python -m nightshift_shop gateway`.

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
COPY lab/services/pyproject.toml lab/services/
# uv checks every package against its hash in uv.lock. --locked can't be used,
# because it needs the manifests of all workspace members. CI checks the lock itself.
RUN uv sync --frozen --no-dev --package nightshift-shop --no-install-workspace
COPY lab/services/src lab/services/src
RUN uv sync --frozen --no-dev --package nightshift-shop --no-editable

FROM python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS runtime
RUN rm -rf /usr/local/bin/pip* \
    /usr/local/lib/python3.15/site-packages/pip* \
    /usr/local/lib/python3.15/ensurepip
COPY --from=build /app/.venv /app/.venv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["/app/.venv/bin/python", "-m", "nightshift_shop"]
