# Real-Data Evaluation Suite (`evals/`)

V1 Pilot MVP acceptance harness for Evals 1–4 (see [prd.md](../prd.md#6-real-data-evaluation-suite--v1-acceptance-criteria) and [evals_research.md](../docs/research/evals_research.md)).

## Hard Rules
- **Zero synthetic building savings numbers.** Every fetch script downloads real public data into gitignored `evals/datasets/raw/` and prepares daily/monthly CSVs in gitignored `evals/datasets/cache/`.
- **Zero custom M&V math.** Statistical checks in `evals/metrics.py` evaluate deterministic outputs produced by `modules/mv_engine/` (`opendsm`) via the `LiveMCPPipelineAdapter` protocol.
- **Strict module isolation.** `evals/contracts_adapter.py` mirrors the V1 PRD tool output schemas locally and calls the live 5-tool MCP server (`modules/mcp_server/`).

## Fetching Public Datasets

```powershell
# Inspect pinned URLs & checksums without downloading
.venv\Scripts\python.exe -m evals.datasets.fetch_syracuse --dry-run
.venv\Scripts\python.exe -m evals.datasets.fetch_bdg2 --dry-run

# Fetch Eval 1 & Eval 3 fixtures (OpenDSM full-year treatment Parquet + RMV2.0)
.venv\Scripts\python.exe -m evals.datasets.fetch_all --datasets rmv2 opendsm

# Fetch Eval 2 BDG2 raw commercial meters (Fox_office_Clayton, Peacock_office_Effie, Robin_office_Gayle)
.venv\Scripts\python.exe -m evals.datasets.fetch_bdg2

# Fetch Eval 1 Syracuse Dormitory Retrofit fail-closed units (~150-180 MB per CSV file)
.venv\Scripts\python.exe -m evals.datasets.fetch_syracuse --units 341_1 341_2
```

## Dataset Notes
- **Eval 1 (True Retrofit Savings + Fail-Closed Check):**
  - **Syracuse Figshare `27155988`** (`341_1`, `341_2`): Academic-year monitoring (~317 total days, <329-day CalTRACK requirement). Verifies `fit_baseline` fails closed with zero fabricated savings emitted.
  - **OpenDSM `hourly_data_0.parquet`** (`110596`, `120841`, `116750`, `116756`): Full-year 365-day NREL ComStock treatment meters verifying statistically significant positive savings against the untouched stationary BDG2 control cohort.
- **Eval 2 (BDG2 Stationary Commercial Buildings, 2016 vs. 2017):**
  - `Fox_office_Clayton` (`US/Mountain`), `Peacock_office_Effie` (`US/Eastern`), `Robin_office_Gayle` (`Europe/London`).
- **V2 NRE Staging Note:** `Rat_office_Adele` (BDG2 `Rat` site, 408,000 sqft, `US/Eastern`) is staged in `BDG2_V2_NRE_STAGING_BUILDINGS` for V2 Non-Routine Event (PELT change-point) testing due to its observed **+33.09%** year-over-year load shift between 2016 and 2017. `Panther_education_Rosalie` was replaced because of missing-day gaps failing the CalTRACK baseline sufficiency gate.

## Running Tests & Harness

```powershell
# Run full test suite
.venv\Scripts\python.exe -m pytest

# Lint check
.venv\Scripts\python.exe -m ruff check evals/

# Run live end-to-end eval suite (Evals 1–4)
.venv\Scripts\python.exe -m evals.runner --eval all --output evals/outputs/latest_eval.json
```
