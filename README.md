# `meter-audit`

A local-first, deterministic M&V 2.0 file-preparation and pre-audit verification companion for building retrofit projects. It pairs a stateless Python Model Context Protocol (MCP) server wrapping OpenEEmeter (`opendsm`) with an interactive **MCP Apps (`SEP-1865`)** review board (`ui://meter-audit/review-board`) for visual pre-audit review, Bluebeam-style markup, North American compliance screening, and SHA-256 audit evidence bundles—with zero cloud hosting.

## Requirements

- **Python** `3.11–3.13`
- **[`uv`](https://docs.astral.sh/uv/)**
- *(Optional)* **Docker** for the single-mount local stdio sandbox
- *(Optional)* **Node.js** for previewing the UI component library in Storybook

## Quick Setup

```powershell
# Install locked dependencies
uv sync
```

## Launching the MCP App

The interactive review board is served as an **MCP Apps (`SEP-1865`)** resource (`ui://meter-audit/review-board`) by `modules.mcp_server` inside MCP Apps-compatible hosts—not via `apps.demo_ui`.

### 1. Desktop Extension (`.mcpb`) — Recommended

Build the 1-click `.mcpb` bundle (`manifest_version: "0.4"`, `server.type: "uv"`):

```powershell
uv run python -m deploy.mcpb.build_mcpb --output dist/meter-audit.mcpb
```

1. Open `dist/meter-audit.mcpb` in Claude Desktop (or another `.mcpb`-compatible MCP Apps host).
2. Select a local **Project Workspace Folder** (`workspace_dir`). All file reads and writes are strictly confined to this directory using the layout `/raw/`, `/cleaned/`, `/logs/`, and `/exports/`.
3. In chat, run any UI-bound tool (`compare_retrofit_periods`, `calculate_savings`, or `build_exploratory_trend`) to launch the interactive review board inline or fullscreen.

### 2. Local MCP Server (`stdio` or `streamable-http`)

Run the MCP server directly for desktop MCP clients or `npx @modelcontextprotocol/inspector`:

```powershell
# Stdio transport (default)
uv run python -m modules.mcp_server --transport stdio --workspace-dir C:\path\to\workspace

# Streamable HTTP transport (mounts /mcp on http://127.0.0.1:8000)
uv run python -m modules.mcp_server --transport streamable-http --host 127.0.0.1 --port 8000 --workspace-dir C:\path\to\workspace
```

### 3. Single-Mount Local Docker Sandbox (`stdio`)

Run the air-gapped, read-only container mounted to a single local project folder (compatible with locally synced OneDrive, Google Drive, and Dropbox folders):

```powershell
$env:METER_AUDIT_WORKSPACE_DIR = "C:\path\to\workspace"
docker compose -f deploy/mcpb/docker-compose.sandbox.yml run --rm -T meter-audit-sandbox
```

## Development & Preview

```powershell
# Fetch sample public evaluation datasets (stored locally, gitignored)
uv run python -m evals.datasets.fetch_all --datasets rmv2 opendsm
uv run python -m evals.datasets.fetch_bdg2
uv run python -m evals.datasets.fetch_syracuse --units 341_1 341_2

# Preview the MCP App design-system components in a browser (mock fixtures only)
npm --prefix packages/mcp-app-ui run storybook

# Legacy v2.2 CLI & 1-page Starlette dev preview (frozen; does not serve the MCP App)
uv run python -m apps.demo_ui --list-datasets
uv run python -m apps.demo_ui --dataset opendsm_110596 --rate 0.15 --co2-factor 0.40
uv run python -m apps.demo_ui --serve

# Run tests, lint, and type checks
uv run pytest
uv run ruff check .
uv run mypy contracts modules apps evals deploy/mcpb
```

## Project Layout

```text
.
├── contracts/   # Versioned Pydantic v2 models & Draft 2020-12 JSON Schemas
├── modules/     # ingestion, weather, mv_engine, mcp_server, mcp_app, reporting
├── packages/    # mcp-app-ui (host-adaptive React/Tailwind/Radix design system)
├── deploy/      # mcpb (.mcpb builder, manifest.json, local Docker sandbox)
├── apps/        # demo_ui (frozen legacy v2.2 CLI runner & Starlette dev preview)
└── evals/       # Real-data evaluation harness & dataset fetchers
```
