# Real-Data Evaluation Suite (`evals/`)

V1 Pilot MVP acceptance harness for Evals 1–4 (see [prd.md](../prd.md#6-real-data-evaluation-suite--v1-acceptance-criteria) and [evals_research.md](../docs/research/evals_research.md)).

## Hard Rules
- **Zero synthetic building savings numbers.** Every fetch script downloads real public data into gitignored `evals/datasets/raw/` and prepares daily/monthly CSVs in gitignored `evals/datasets/cache/`.
- **Zero custom M&V math.** Statistical checks in `evals/metrics.py` evaluate deterministic outputs produced by `modules/mv_engine/` (`opendsm`) via the `MV2PipelineAdapter` protocol.
- **Strict module isolation.** While `contracts/` and `modules/*` are pending, `evals/contracts_adapter.py` mirrors the V1 PRD tool output schemas locally with frozen Pydantic v2 models.

## Fetching Public Datasets

```powershell
# Inspect pinned URLs & checksums without downloading
python -m evals.datasets.fetch_syracuse --dry-run
python -m evals.datasets.fetch_bdg2 --dry-run

# Fetch lightweight Eval 3 reference fixtures
python -m evals.datasets.fetch_all --datasets rmv2 opendsm

# Fetch Eval 2 BDG2 raw commercial meters (uses media.githubusercontent.com)
python -m evals.datasets.fetch_bdg2

# Fetch Eval 1 Syracuse Dormitory Retrofit units (~150-180 MB per CSV file)
python -m evals.datasets.fetch_syracuse --units 341_1 341_2
```

> **Syracuse control-channel note:** All 8 units (`341_1`..`341_8`) in Figshare `27155988` were retrofitted in Summer 2022. By default, Eval 1 compares retrofitted `hvac_kwh` against real within-building unretrofitted `non_hvac_kwh` (`overall - hvac`). Pass `--external-controls-dir` to `fetch_syracuse` to register separate unretrofitted building CSVs if obtained from the authors.

## Running Tests & Harness

```powershell
# Run isolated unit/integration tests (works before modules/* land)
pytest evals/tests -v

# Lint check
ruff check evals/

# Run live end-to-end eval suite once contracts/ and modules/* are merged
python -m evals.runner --eval all --output evals/outputs/latest_eval.json
```
