# syntax=docker/dockerfile:1.7
# Hardened multi-stage image for remote meter-audit MCP server (Streamable HTTP).
# Uses python:3.13-slim (glibc) for pinned scientific wheels (pandas, pyarrow, opendsm).

FROM ghcr.io/astral-sh/uv:0.13.5 AS uv_bin

FROM python:3.13-slim-bookworm AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY --from=uv_bin /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./

RUN uv sync --frozen --no-dev --no-install-project


FROM python:3.13-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PATH="/app/.venv/bin:$PATH" \
    HOME=/tmp \
    TMPDIR=/tmp \
    MPLCONFIGDIR=/tmp/matplotlib \
    METER_AUDIT_REMOTE_MODE=1 \
    METER_AUDIT_HOST=127.0.0.1 \
    METER_AUDIT_PORT=8000

RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=root:root /app/.venv /app/.venv
COPY --chown=root:root contracts /app/contracts
COPY --chown=root:root modules /app/modules

# Ensure no write permissions for appuser inside /app (read-only rootfs compatible).
RUN chmod -R a+rX /app/.venv /app/contracts /app/modules

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('METER_AUDIT_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3).read()"

CMD ["python", "-m", "modules.mcp_server", "--transport", "streamable-http", "--remote-mode"]
