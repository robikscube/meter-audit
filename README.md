# `meter-audit`

An automated M&V 2.0 retrofit savings verifier for small and mid-sized buildings. Upload pre- and post-retrofit utility meter data (electricity or natural gas) to profile and normalize inputs, retrieve aligned historical weather, run deterministic OpenEEmeter (`opendsm`) baseline and savings models through a stateless Model Context Protocol (MCP) server, and generate grounded savings reports.

## Requirements

- **Python** `3.11–3.13`
- **[`uv`](https://docs.astral.sh/uv/)**

## Quick Setup

```powershell
# Install locked dependencies
uv sync

# Fetch sample public evaluation datasets (stored locally, gitignored)
uv run python -m evals.datasets.fetch_all --datasets rmv2 opendsm
uv run python -m evals.datasets.fetch_bdg2
uv run python -m evals.datasets.fetch_syracuse --units 341_1 341_2

# Run the CLI demo
uv run python -m apps.demo_ui --list-datasets
uv run python -m apps.demo_ui --dataset opendsm_110596 --rate 0.15 --co2-factor 0.40

# Launch the 1-page web demo UI (http://127.0.0.1:8000)
uv run python -m apps.demo_ui --serve

# Start the stateless MCP server (stdio)
uv run python -m modules.mcp_server --transport stdio

# Run tests, lint, and type checks
uv run pytest
uv run ruff check .
uv run mypy contracts modules apps evals
```

## Project Layout

```text
.
├── contracts/   # Versioned Pydantic v2 models & Draft 2020-12 JSON Schemas
├── modules/     # ingestion, weather, mv_engine, mcp_server, reporting
├── apps/        # demo_ui (CLI runner & Starlette web UI)
└── evals/       # Real-data evaluation harness & dataset fetchers
```
