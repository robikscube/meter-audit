# Real-Data Evaluation Suite (`evals/`)

Real-data acceptance harness for **Evals 1–12** across the deterministic **19-tool** `meter-audit` MCP server (`modules/mcp_server/`, `SCHEMA_VERSION = "2.7.0"`), using real public building datasets and offline packaging/sandbox invariants.

## Hard Rules
- **Zero synthetic building savings numbers.** Every fetch script downloads real public data into gitignored `evals/datasets/raw/` and prepares daily/monthly/hourly CSVs in gitignored `evals/datasets/cache/`.
- **Zero custom M&V math.** Statistical checks in `evals/metrics.py` and `evals/v2_*_evals.py` validate deterministic outputs produced by `modules/mv_engine/` (`opendsm`, `ruptures`, Annex B MDS, and compliance profiles) via the live MCP server and `LiveMCPPipelineAdapter`.
- **Strict module isolation.** `evals/` depends on `contracts/` and sibling modules read-only, exercising the live 19-tool MCP server (`modules/mcp_server/`), reporting/grounding verifier (`modules/reporting/`), SEP-1865 MCP App (`modules/mcp_app/`), and `.mcpb` / Docker sandbox packaging (`deploy/mcpb/`).

## Fetching Public Datasets

```powershell
# Inspect pinned URLs & checksums without downloading
uv run python -m evals.datasets.fetch_syracuse --dry-run
uv run python -m evals.datasets.fetch_bdg2 --dry-run

# Fetch Eval 1, Eval 3 & Eval 7/12 fixtures (OpenDSM full-year treatment Parquet + LBNL RMV2.0)
uv run python -m evals.datasets.fetch_all --datasets rmv2 opendsm

# Fetch Eval 2 & Eval 6/12 BDG2 commercial meters (Fox_office_Clayton, Peacock_office_Effie, Robin_office_Gayle, Rat_office_Adele)
uv run python -m evals.datasets.fetch_bdg2

# Fetch Eval 1/5/7/9/10/11/12 Syracuse Dormitory Retrofit fail-closed units (~150-180 MB per CSV file)
uv run python -m evals.datasets.fetch_syracuse --units 341_1 341_2
```

## Evaluation Matrix (Evals 1–12)
- **Eval 1 (True Retrofit Savings + Fail-Closed Check):**
  - **Syracuse Figshare `27155988`** (`341_1`, `341_2`): Academic-year monitoring (~317 total days, <329-day CalTRACK requirement). Verifies `fit_baseline` fails closed with zero fabricated savings emitted.
  - **OpenDSM `hourly_data_0.parquet`** (`110596`, `120841`, `116750`, `116756`): Full-year 365-day NREL ComStock treatment meters verifying statistically significant positive savings against the untouched stationary BDG2 control cohort.
- **Eval 2 (Messy Data & False-Positive Check):** BDG2 stationary commercial buildings (`Fox_office_Clayton`, `Peacock_office_Effie`, `Robin_office_Gayle`, 2016 vs. 2017) verifying clean ingestion and ~0% false-positive savings within uncertainty bounds.
- **Eval 3 (Reference Engine Parity):** OpenDSM `load_test_data` & LBNL `RMV2.0` (`rmv2_1`) parity matching direct `opendsm` calls within `1e-6`.
- **Eval 4 (Zero-Hallucination Audit):** Automated number-grounding verification confirming 100% of numeric claims across generated reports trace verbatim to deterministic `modules/mv_engine/` JSON.
- **Eval 5 (V2 Partial-Data UX):** Syracuse `341_1`/`341_2` fail-closed `INSUFFICIENT_DATA`, `NOT AUDIT-READY` banner, exact missing months, zero leaked savings keys, and `403` PDF refusal.
- **Eval 6 (V2 NRE Change-Point Detection):** BDG2 `Rat_office_Adele` (2016 vs. 2017 +33.09% load shift) verifying PELT `detect_nre` flags shifts without altering `opendsm` savings.
- **Eval 7 (V2.1 Hourly AMI Parity + Section 9 Zero-Dropout):** OpenDSM `110596` hourly non-solar parity (`8,759` hrs) and Syracuse `341_1` warm-season standby preservation vs. 57-day dropout nulling and CalTRACK §2.2.1.4 zero-to-null conversion.
- **Eval 8 (V2.1 Dual-Fuel, Bilingual Grounding & Evidence Bundle):** RMV2.0 `rmv2_1` + OpenDSM `110596` + Syracuse `341_1` verifying EN/FR bilingual grounding, ISO 50015 / IPMVP Option C checklist, deterministic SHA-256 ZIP, and `403 NOT_AUDIT_READY` export refusal.
- **Eval 9 (V2.2 Pre-vs-Post Comparison & ADC-Noise Floor):** Live `compare_retrofit_periods` fail-closed Syracuse Pre+Post check, companion ADC-noise floor dropout detection (`57/57` nulled, `82/82` warm preserved), and OpenDSM `110596` full (`365d`) & partial (`181d`) reporting parity with EN/FR grounding.
- **Eval 10 (Gate 2.5 Audit Evidence Bundle & `.mcpb`):** Structured 16-file SHA-256 bundle + offline `verify_audit_bundle`, 1-byte tamper rejection (`3/3`), Syracuse fail-closed refusal, `workspace_dir` traversal rejection (`6/6`), and `.mcpb` (`manifest_version: "0.4"`, `server.type: "uv"`) archive validation.
- **Eval 11 (Gate 2.6 MCP App Review Board & Sandbox):** `SEP-1865` `ui://` progressive enhancement + empty `connectDomains` CSP, eager `/logs/pre_audit_flags.json` persistence with immutable `/raw/`, app-tool containment (`5/5`), `< 1 MiB` pagination, Docker sandbox hardening invariants, and `.mcpb` 19-tool validation.
- **Eval 12 (Gate 2.7 Compliance Profiles, MDS Triage & LBNL Rule 1 NRE):**
  - **EpiSensor Annex B MDS Parity & Hourly Guardrail:** Exact Annex B FSU/MDS inversion (`n=24, m=12, p=2, CV(RMSE)=4.5%, F=10.7%, 90% CL => t=1.717144, FSU=27.3399%`), monthly-to-daily granularity-upgrade projection (`12.3334%` -> `3.4406%` at `rho=0.5`), negative-`rho` `n_prime_effective` clamp, and OpenDSM `110596` hourly AMI mandatory `HOURLY_AUTOCORR_CAVEAT` + companion daily-aggregated CV(RMSE) and MDS.
  - **6 North American Compliance Profiles:** Binding gate pass and fail-closed verification across `ashrae_14_2023`, `ieso_epp_v1_2_2`, `ieso_xlerate_v3_2`, `ens_p4p`, `hq_sge_sem`, and `cpuc_nmec_v2_1`, plus Syracuse `341_1` fail-closed rejection.
  - **LBNL Rule 1 NRE Post-Filtering:** Synthetic suppression (`slope < 0.75` or segment `< 14` days), LBNL `RMV2.0` `rmv2_1` spurious PELT break suppression (`14 -> 0`), and BDG2 `Rat_office_Adele` true step-change preservation (`3 -> 3`).
  - **Static Factor Checklist Containment & EN/FR Grounding:** Live `record_static_factor_checklist` persistence to `/logs/pre_audit_flags.json` and `/logs/pre_audit_checklist.md` with immutable `/raw/` hashes, unset-workspace & path-traversal rejection (`3/3`), and BDG2 `Fox_office_Clayton` EN/FR grounding (`0` ungrounded claims + tamper rejection).

## Running Tests & Harness

```powershell
# Run full offline pytest suite (excluding live network OpenDSM parity download)
uv run pytest -k "not parity_load_test_data" -q

# Run Gate 2.7 Eval 12 unit & integration tests
uv run pytest evals/tests/test_v2_7_eval12.py -v

# Lint and type-check evals
uv run ruff check evals/
uv run mypy evals/

# Run live end-to-end eval suite (all Evals 1–12)
uv run python -m evals.runner --eval all --output evals/outputs/latest_eval.json

# Run a single eval (e.g., Gate 2.7 Eval 12)
uv run python -m evals.runner --eval 12 --output evals/outputs/eval12.json
```
