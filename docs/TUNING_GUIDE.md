# Tuning Guide — Fine-Tuning & Customization Playbook

Everything that controls underwriting policy, PDF discovery, parsing, and persistence is isolated in top-level constants and small pure functions.

## 1. Adjusting Underwriting Formulas (`calculator.py`)

All configurable math constants sit at the top of [calculator.py](../calculator.py):

```python
YEAR_WEIGHTS: tuple[float, ...] = (0.50, 0.30, 0.20)

LOW_RISK_MIN_PLACEMENT_RATE: float = 0.75
LOW_RISK_MIN_COMPLETION_RATE: float = 0.85
MODERATE_RISK_MIN_PLACEMENT_RATE: float = 0.50
MODERATE_RISK_MIN_COMPLETION_RATE: float = 0.70
```

- **Changing 3-year weights:** Edit `YEAR_WEIGHTS` (ordered `[latest, year-1, year-2]`). Because `_weighted_average()` re-normalizes over non-`None` entries per metric, weights do not even strictly need to sum to `1.0`, though keeping them summing to `1.0` makes reading them intuitive.
- **Changing placement/completion risk cutoffs:** Adjust the four `*_MIN_*` constants.
- **Adding a salary floor to `risk_tier`:** Currently `determine_risk_tier(adj_placement_rate, completion_rate)` ignores salary (a college placing 80% at a low salary classifies as `Low Risk`). To incorporate salary:
  1. Add a constant such as `LOW_RISK_MIN_SALARY_INR: float = 600000.0`.
  2. Pass `weighted_median_salary` into `determine_risk_tier(...)`.
  3. Require `weighted_median_salary is not None and weighted_median_salary >= LOW_RISK_MIN_SALARY_INR` for `RISK_LOW`.
  4. Update the helper subtitle in `templates/partials/metrics_card.html` and add tests in `tests/test_calculator.py`.
- **Adding a max recommended loan metric:** Compute `max_loan = probable_income * LOAN_MULTIPLIER` (when `probable_income is not None`) inside `calculate_metrics()`, return it in the metrics dictionary, and render it as a tile in `templates/partials/metrics_card.html`.
- **Switching `intake` denominator to *sanctioned intake*:** Currently `cohort = intake + lateral_entry`, where `intake` maps to *No. of first year students admitted in the year*. To evaluate completion against *sanctioned intake* instead:
  1. Update `_detect_columns()` in `parser.py` to prefer the `"intake in the year"` column (instead of `"admitted in the year"`).
  2. Decide whether `lateral_entry` should be excluded (`cohort = intake_safe`) inside `calculate_metrics()`.
  3. Relabel the `Admitted Intake` column header in `templates/confirm.html` and update fixture assertions in `tests/test_parser.py` and `tests/test_calculator.py`.

## 2. Adding a New Database Field

Follow this checklist so persistence, UI, CSV export, and tests stay consistent:

1. **Schema (`db.py`):** Add the column to `CREATE TABLE evaluations` or `yearly_placements` in `init_db()`. *(For an existing `nirf_records.db`, also run an `ALTER TABLE ... ADD COLUMN ...` via the `sqlite3` CLI or recreate the DB file.)*
2. **Queries (`db.py`):** Add the column to `save_evaluation()`, `replace_evaluation()`, `_insert_yearly_rows()` (if yearly), and `SUMMARY_CSV_FIELDS` or `YEARLY_CSV_FIELDS` for wide CSV export. Add a sort entry to `SORT_ALLOWLIST` if sortable.
3. **Math / Parsing (`calculator.py` / `parser.py`):** Compute or extract the field if derived from the PDF or formulas.
4. **Routes (`app.py`):** Read it from form data in `_parse_yearly_form()` or `confirm()`, pass it into `eval_payload`, and add a sort label to `SORT_LABELS` if sortable.
5. **Templates:**
   - `templates/confirm.html` — add the editable input (with `hx-post="/recalculate"` attributes if it affects metrics).
   - `templates/partials/metrics_card.html` — display it if calculated live.
   - `templates/records.html` & `templates/partials/record_detail.html` — display it in the table and/or modal.
6. **Tests:** Add assertions covering the new field in `tests/test_calculator.py` and/or `tests/test_parser.py`.

## 3. Tuning PDF Search & Candidate Scoring

### Search Queries & Download Limits (`searcher.py`)
- Edit `build_queries()` to change query phrasing, add additional fallback tiers, or target additional domains.
- Adjust `MAX_CANDIDATES` (default `5`), `DOWNLOAD_TIMEOUT` (default `15.0` s), `MAX_DOWNLOAD_BYTES` (default `35 MB`), or `DEFAULT_MAX_AGE_SECONDS` (default `2` hours) at the top of [searcher.py](../searcher.py).
- Note: TLS verification (`verify=True`) is intentionally left enabled. If a college `.ac.in` server fails TLS validation, the app surfaces a clear message suggesting manual browser download + upload.

### Scoring Weights & Program Mapping (`parser.py`)
- **Adding or renaming programs:** Update `PROGRAM_HEADER_MAP` and `ALL_KNOWN_PROGRAM_HEADERS` in [parser.py](../parser.py). `app.py` and `templates/index.html` read `PROGRAM_HEADER_MAP` directly, so new entries appear in the dropdown automatically.
- **Adjusting Page-1 score weights:** Modify point allocations inside `score_page1_text()` (`dcs_pts = 30.0`, `cat_pts = 25.0`, `year_pts = 20.0`, and `ratio * 0.25` for name match).
- **Updating regexes if NIRF changes layout:**
  - Institute ID pattern: `INSTITUTE_ID_RE = re.compile(r"\b(IR-[A-Z]-[A-Z]-\d+)\b", re.IGNORECASE)`
  - Academic year pattern: `YEAR_RANGE_RE = re.compile(r"\b(20\d{2}\s*-\s*\d{2,4})\b")`
  - Section end markers: `SECTION_END_MARKERS`
  - Boilerplate name tokens (fallback only): `BOILERPLATE_TOKENS`
  - Column keyword detection & positional fallbacks: `_detect_columns()`
  - Null/missing cell markers: `NULL_MARKERS`

## 4. Updating Unit Tests

- Store sanitized offline test inputs under `tests/fixtures/` (modeled after [sample_dcs.json](../tests/fixtures/sample_dcs.json)) so tests never rely on live web access.
- Add formula edge-case tests in [test_calculator.py](../tests/test_calculator.py) whenever changing `YEAR_WEIGHTS`, cohort rules, or risk thresholds.
- Add salary strings, Page-1 header variants, or table column layouts to [test_parser.py](../tests/test_parser.py) whenever encountering a new NIRF PDF layout.
- Run the full suite after edits:
  ```bash
  .venv/bin/python -m pytest -v tests
  ```
