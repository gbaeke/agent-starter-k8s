# One Dockerfile for every Python service; SERVICE is the folder (agent, mcp-weather, bff, cli).
# Build context is the repository root, so libs/common is available to every service.
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
ARG SERVICE
WORKDIR /app/${SERVICE}
COPY libs/common /app/libs/common
COPY ${SERVICE}/pyproject.toml ${SERVICE}/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable --no-install-project
COPY ${SERVICE}/ ./

FROM python:3.13-slim
ARG SERVICE
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="weather-${SERVICE}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /app/${SERVICE} /app/${SERVICE}
WORKDIR /app/${SERVICE}
ENV PATH="/app/${SERVICE}/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 APP_VERSION=${VERSION}
USER 10001
