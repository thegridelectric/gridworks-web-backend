# syntax=docker/dockerfile:1
#
# The web backend as one image. CI publishes it as
# ghcr.io/thegridelectric/web-backend:<YYYYMMDD>__<short sha> (image.yml);
# a local build takes the same tag with a __dirty suffix (README "The
# image").
#
# The image holds the api and gateway packages with their locked
# dependencies and runs python. Its command picks the process: `-m api`
# (the REST API on BACKEND_API_PORT, the default) or `-m gateway` (the
# realtime gateway on 8100). Every setting is a BACKEND_ environment
# variable (template.env lists them); no .env is baked in. The FLO re-run
# solver (the `rerun` dependency group) is a laptop tool and is not
# installed.
#
#     docker run --env-file backend.env -p 8000:8000 <image>
#     docker run --env-file backend.env -p 8100:8100 <image> -m gateway

FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
# --frozen installs the lock as it is. --locked would first check the lock
# against pyproject.toml, which names the rerun group's bruce package at
# ../optimal-flexibility, and the image does not install it.
RUN uv sync --frozen --no-dev && rm -rf /root/.cache/uv

FROM python:3.12-slim-bookworm
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY api/ api/
COPY gateway/ gateway/
RUN groupadd --gid 1000 backend \
    && useradd --uid 1000 --gid 1000 --create-home backend
USER backend
ENV PATH="/app/.venv/bin:$PATH"
ENTRYPOINT ["python"]
CMD ["-m", "api"]
