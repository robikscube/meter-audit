# meter-audit Contractor Workspace Harness (`AGENTS.md`)

> **Local-First Pre-Audit Verification Companion** — Read-only review board + deterministic OpenDSM M&V 2.0 MCP tools.  
> **Do not store API keys, passwords, or unrelated client projects inside this folder.**

---

## 1. Required Single-Project Folder Layout

All file reads and writes are strictly confined to this workspace directory:

| Folder | Rule | Contents |
| :--- | :--- | :--- |
| **`/raw/`** | **Immutable — Never Modify or Delete** | Original client utility bills (PDF, CSV, XLSX, Green Button ESPI XML) and source weather files. Keep filenames traceable to what the client delivered. |
| **`/cleaned/`** | **Versioned Prep Only** | Normalized, chat-agent-prepared CSV/XLSX tables (e.g. `site_a_electric_daily_v1.csv`). Never overwrite `/raw/`; write a new versioned file and document every cleanup step. |
| **`/logs/`** | **Eager Non-Destructive Audit Trail** | `pre_audit_flags.json` and `pre_audit_checklist.md` (persisted automatically from the review board), plus deterministic baseline model JSON artifacts under `logs/baseline_models/`. |
| **`/exports/`** | **Final Deliverables & Evidence Bundles** | ReportLab executive PDFs, RETScreen CSV/XLSX handoffs, and SHA-256 Audit Evidence Bundles (`.zip` + `manifest.json`). |

---

## 2. The Golden Rule — Deterministic M&V Math Only

- **AI agents handle pre- and post-processing only:** inferring messy bill schemas, normalizing units/timestamps, writing versioned files to `/cleaned/`, translating statistical outputs into plain English, and organizing pre-audit notes.
- **Never invent, estimate, or interpolate** kWh savings, weather-normalized baselines, dollar savings, carbon reductions (`CO₂e`), uncertainty bounds, or ASHRAE Guideline 14 metrics (`CV(RMSE)`, `NMBE`, `R²`).
- **Every number in any client-facing summary must trace verbatim** to deterministic JSON output produced by the `meter-audit` MCP server (`opendsm`).
- After cleaning a file into `/cleaned/`, re-invoke the deterministic MCP tools (`profile_meter_file`, `fetch_weather`, `compare_retrofit_periods`, etc.) on the `/cleaned/` file.

---

## 3. Read-Only Review Board Guardrails

- The interactive `SEP-1865` review board is **read-only and non-destructive**.
- **Pre-audit flags** (`Save Flag` -> `/logs/pre_audit_flags.json`) annotate suspect intervals, missing months, zero-dropout spans, PELT change points, or cold-climate slope breaks for human review. Flags **never** delete data points, mutate `/raw/`, or re-run statistical models.
- **No click-to-exclude or silent overrides:** never silently drop utility bills or meter intervals to improve model fit.
- **Partial / Insufficient Baselines Fail Closed:** when you see the permanent red **`NOT AUDIT-READY — INSUFFICIENT BASELINE DATA`** banner, do **not** quote savings or attempt certified PDF/bundle exports. Collect the listed missing months or deliver exploratory trend observations only.

---

## 4. Cloud-Synced Folders (OneDrive / Google Drive / Dropbox)

- If this project folder lives inside OneDrive, Google Drive, or Dropbox, enable **"Always keep on this device"** / offline availability so online-only placeholder stubs are readable locally and inside Docker.
- Leave cloud-sync metadata files (e.g., `desktop.ini`, `.dropbox`, `.tmp.driveupload`, `.DS_Store`) untouched.
- Verify finished evidence bundles offline using `verify_audit_bundle` before sending deliverables to auditors or clients.
