# One Dockerfile, one image per service:
#   docker build --build-arg SERVICE=payments-api -t faultline/payments-api .
# Each image contains only that service, its libs and its dependencies.

ARG PYTHON_IMAGE=python:3.13-slim

# ---------- stage 1: build the virtualenv ----------
FROM ${PYTHON_IMAGE} AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
ARG SERVICE
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Layer 1: third-party dependencies only. Changes rarely -> cached.
COPY pyproject.toml uv.lock ./
COPY libs/common/pyproject.toml libs/common/
COPY services/payments-api/pyproject.toml services/payments-api/
COPY services/ledger-worker/pyproject.toml services/ledger-worker/
COPY services/provider-sim/pyproject.toml services/provider-sim/
COPY services/reconciler/pyproject.toml services/reconciler/
RUN uv sync --frozen --no-dev --package "${SERVICE}" --no-install-workspace

# Layer 2: our code. Changes often -> rebuilt in seconds.
COPY libs libs
COPY services/${SERVICE} services/${SERVICE}
RUN uv sync --frozen --no-dev --package "${SERVICE}" --no-editable

# ---------- stage 2: runtime ----------
FROM ${PYTHON_IMAGE}
ARG SERVICE
LABEL org.opencontainers.image.source="https://github.com/Ann20-dev/faultline" \
      org.opencontainers.image.title="faultline-${SERVICE}"
# Remove pip from the runtime: the app never installs anything at runtime, and the
# base image's pip vendors its own urllib3/msgpack copies that Trivy flags as HIGH.
# Less software shipped = less to patch.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && rm -rf /usr/local/lib/python3*/site-packages/pip* \
           /usr/local/lib/python3*/ensurepip \
           /usr/local/bin/pip*
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER 10001
# No CMD default that guesses: each deployment says which process it runs
# (an API, a relay, a worker...). See compose.yaml / the Helm chart.
