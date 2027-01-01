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
| **`/logs/`** | **Eager Non-Destructive Audit Trail** | `pre_audit_flags.json` and `pre_audit_checklist.md` (persisted automatically from the review board and `record_static_factor_checklist`), plus deterministic baseline model JSON artifacts under `logs/baseline_models/`. |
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

## 4. Program Compliance Triage, MDS & Static Factor Checklist (`v2.7.0`)

- **Versioned Program Compliance Profiles (`program_profile`):** Pass an explicit `program_profile` preset on `evaluate_fit` and `compare_retrofit_periods` (`ashrae_14_2023` default, `ieso_epp_v1_2_2`, `ieso_xlerate_v3_2`, `ens_p4p`, `hq_sge_sem`, or `cpuc_nmec_v2_1`) to screen fit, data coverage, uncertainty, and payout-cliff gates fail-closed.
- **Program Profile Routing (Location Awareness — `v2.7.1`):**
  - Never silently switch compliance profiles based on location. The deterministic M&V engine always runs the explicit `program_profile` passed to it (defaulting to `ashrae_14_2023`).
  - When a tool response includes `jurisdiction_hint` with `requires_user_confirmation: true` and a non-empty `suggested_profiles` list (and the engineer has not already named a program), proactively prompt the engineer to choose between the suggested regional profile(s) or the default `ASHRAE Guideline 14-2023` (`ashrae_14_2023`) profile, then re-run screening with the confirmed `program_profile` ID.
- **Annex B MDS Triage:** Report only deterministic Minimum Detectable Savings (`F_min` % and `MWh/yr`), payout-cliff verdicts, monthly-to-daily granularity-upgrade projections, and—for hourly AMI models—the mandatory `HOURLY_AUTOCORR_CAVEAT` alongside companion daily-aggregated CV(RMSE)/MDS emitted by `evaluate_fit`.
- **LBNL Rule 1 NRE Post-Filtering:** On `detect_nre` and `compare_retrofit_periods`, Rule 1 filters noisy `ruptures` PELT breaks (`slope >= 0.75`, `minimum_segment_length >= 14` days) while preserving raw PELT counts as metadata—report filtered high-confidence breaks as primary flags without altering verified `opendsm` savings.
- **Pre-Retrofit Static Factor Checklist (`record_static_factor_checklist`):** Before locking a baseline, prompt the user in chat across all **5 utility disqualifier dimensions** (`upcoming_24mo_renovations`, `occupancy_or_shift_changes`, `planned_solar_pv_or_ev`, `fuel_switching_boundaries`, and `pos_rebate_clawback_conflicts`) and call `record_static_factor_checklist` to persist responses non-destructively to `/logs/pre_audit_flags.json` and `/logs/pre_audit_checklist.md` (never mutating `/raw/`).

---

## 5. Cloud-Synced Folders (OneDrive / Google Drive / Dropbox)

- If this project folder lives inside OneDrive, Google Drive, or Dropbox, enable **"Always keep on this device"** / offline availability so online-only placeholder stubs are readable locally and inside Docker.
- Leave cloud-sync metadata files (e.g., `desktop.ini`, `.dropbox`, `.tmp.driveupload`, `.DS_Store`) untouched.
- Verify finished evidence bundles offline using `verify_audit_bundle` before sending deliverables to auditors or clients.

---

## 6. Windows Offline OCR Prerequisite (`onnxruntime`)

- Local scanned-PDF OCR (`ingest_raw_document` / `profile_meter_file` via offline `rapidocr` + `onnxruntime`) requires the **Microsoft Visual C++ 2019–2022 Redistributable (x64)** (`vc_redist.x64.exe`) on Windows workstations.
- **Troubleshooting:** If Windows raises `ImportError: DLL load failed while importing onnxruntime_pybind11_state`, install the official `vc_redist.x64.exe` package from Microsoft, restart Claude Desktop, and retry. No external OCR binaries (such as Tesseract) or internet downloads are required.
