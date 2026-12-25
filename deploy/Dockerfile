# syntax=docker/dockerfile:1.7
# Hardened multi-stage distroless image for remote meter-audit MCP server (Streamable HTTP).
# Builder installs standalone CPython 3.13 (glibc) via uv for pinned scientific wheels
# (pandas, pyarrow, opendsm, pypdfium2, ruptures, reportlab); runtime uses minimal Wolfi
# (cgr.dev/chainguard/python:latest) which supplies glibc + libstdc++ + libz.so.1 + CA certs
# with Wolfi apk metadata intact and 0 HIGH/CRITICAL CVEs.

FROM ghcr.io/astral-sh/uv:0.13.5 AS uv_bin

FROM python:3.13-slim-trixie AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_BIN_DIR=/opt/python/bin \
    UV_PYTHON_DOWNLOADS=automatic \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY --from=uv_bin /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./

# Install CPython 3.13 + locked runtime deps, strip bundled ensurepip/pip wheels, and
# normalize read/execute bits in one layer to avoid overlayfs copy-up overhead.
RUN uv python install 3.13 \
    && uv sync --frozen --no-dev --no-install-project --python 3.13 \
    && rm -rf /opt/python/*/lib/python3.13/ensurepip \
        /opt/python/*/lib/python3.13/site-packages/pip* \
        /app/.venv/lib/python3.13/site-packages/pip* \
        /app/.venv/lib/python3.13/site-packages/ensurepip* \
    && chmod -R a+rX /opt/python /app/.venv

COPY contracts /app/contracts
COPY modules /app/modules
RUN chmod -R a+rX /app/contracts /app/modules


FROM cgr.dev/chainguard/python:latest AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PATH="/app/.venv/bin:/opt/python/bin:$PATH" \
    HOME=/tmp \
    TMPDIR=/tmp \
    MPLCONFIGDIR=/tmp/matplotlib \
    METER_AUDIT_REMOTE_MODE=1 \
    METER_AUDIT_HOST=127.0.0.1 \
    METER_AUDIT_PORT=8000

WORKDIR /app

COPY --from=builder --chown=0:0 /opt/python /opt/python
COPY --from=builder --chown=0:0 /app/.venv /app/.venv
COPY --from=builder --chown=0:0 /app/contracts /app/contracts
COPY --from=builder --chown=0:0 /app/modules /app/modules

USER 65532:65532

EXPOSE 8000

ENTRYPOINT []

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import os, urllib.request; port = os.environ.get('METER_AUDIT_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3).read()"]

CMD ["/app/.venv/bin/python", "-m", "modules.mcp_server", "--transport", "streamable-http", "--remote-mode"]
