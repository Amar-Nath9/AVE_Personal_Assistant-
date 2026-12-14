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
ARG AVE_WITH_VOICE=0
ARG AVE_WITH_PRIVACY=0
ARG AVE_WITH_DUPLEX=0
RUN --mount=type=cache,target=/root/.cache/uv set --; \
    if [ "$AVE_WITH_VOICE" = 1 ]; then set -- "$@" --extra voice; fi; \
    if [ "$AVE_WITH_PRIVACY" = 1 ]; then set -- "$@" --extra privacy; fi; \
    if [ "$AVE_WITH_DUPLEX" = 1 ]; then set -- "$@" --extra duplex; fi; \
    uv sync --locked --no-dev --no-editable --package ave-hub "$@"

FROM python:3.12-slim
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
ARG AVE_WITH_VOICE=0
RUN if [ "$AVE_WITH_VOICE" = 1 ]; then apt-get update && apt-get install -y --no-install-recommends libespeak-ng1 && rm -rf /var/lib/apt/lists/*; fi
COPY --from=build /app/.venv /app/.venv
COPY hub/sql hub/sql
RUN install -d -o 10001 -g 10001 -m 0700 /run/ave-duplex /run/ave-issuer
USER 10001:10001
CMD ["uvicorn", "ave_hub.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--ws", "websockets-sansio", "--ws-max-size", "16384", "--ws-max-queue", "8"]
