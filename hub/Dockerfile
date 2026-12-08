FROM ghcr.io/astral-sh/uv:0.9.30 AS uv
FROM python:3.12-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
COPY shared/pyproject.toml shared/pyproject.toml
COPY hub/pyproject.toml hub/pyproject.toml
COPY node-daemon/pyproject.toml node-daemon/pyproject.toml
COPY evals/pyproject.toml evals/pyproject.toml
COPY shared/src shared/src
COPY hub/src hub/src
RUN uv sync --locked --no-dev --no-editable --package ave-hub

FROM python:3.12-slim
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
COPY --from=build /app/.venv /app/.venv
COPY hub/sql hub/sql
USER 10001:10001
CMD ["uvicorn", "ave_hub.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--ws", "websockets-sansio", "--ws-max-size", "16384", "--ws-max-queue", "8"]
