FROM ghcr.io/astral-sh/uv:0.13.16@sha256:492bbd8e3e2c99944a4c1d7b27710e89394d969552b744997797029223094c09 AS uv
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv UV_LINK_MODE=copy uv sync --locked --no-dev --no-install-project

FROM dependencies AS measured-dependencies
RUN --mount=type=cache,target=/root/.cache/uv UV_LINK_MODE=copy uv sync --locked --no-dev --group measurement --no-install-project

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
LABEL org.opencontainers.image.title="Dual Interface Agentic Service (API & MCP, (Domesly))" \
    org.opencontainers.image.source="https://github.com/22f3001505/Dual-Interface-Agentic-Service-API-MCP-Domesly"
WORKDIR /srv
ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=dependencies /srv/.venv .venv
COPY app app
COPY scripts scripts
COPY migrations migrations
COPY alembic.ini .
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/domesly/audit
USER 10001:10001

FROM runtime AS measured
COPY --from=measured-dependencies /srv/.venv .venv
COPY pyproject.toml .

FROM runtime AS release
