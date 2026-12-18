# One Dockerfile for every Python service; SERVICE is the folder (agent, mcp-weather, bff, cli).
# Build context is the repository root, so libs/common is available to every service.
# The base is pinned by digest (the same Python on every build); the runtime stage adds Debian's security
# fixes on top, because the official image is rebuilt later than they come out. To move to a newer base:
# docker pull python:3.13-slim, put its digest in both FROM lines, rebuild, make scan.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
ARG SERVICE
WORKDIR /app/${SERVICE}
COPY libs/common /app/libs/common
COPY ${SERVICE}/pyproject.toml ${SERVICE}/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable --no-install-project
COPY ${SERVICE}/ ./

FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
ARG SERVICE
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="weather-${SERVICE}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
# The services run from their uv-built .venv and never use pip; removing it also removes the packages pip
# carries inside it (setuptools, msgpack, urllib3), which image scans flag.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && rm -rf /usr/local/bin/pip* /usr/local/lib/python3.13/site-packages/pip* /usr/local/lib/python3.13/ensurepip
COPY --from=build /app/${SERVICE} /app/${SERVICE}
WORKDIR /app/${SERVICE}
ENV PATH="/app/${SERVICE}/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 APP_VERSION=${VERSION}
USER 10001
