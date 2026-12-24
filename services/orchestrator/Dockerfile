FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=ghcr.io/gitleaks/gitleaks:v8.30.1 /usr/bin/gitleaks /usr/local/bin/gitleaks
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1 PATH=/srv/.venv/bin:$PATH
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY orchestrator ./orchestrator
# The GitHub client is shared with the API.
COPY --from=api app/github.py ./orchestrator/github.py

FROM base AS test
RUN uv sync --frozen
COPY tests ./tests
CMD ["pytest", "-v", "-p", "no:cacheprovider", "-n", "4"]

FROM base AS orchestrator
CMD ["python", "-m", "orchestrator.main"]
