# Internals Guide — How It Works Under the Hood

This document covers the directory layout, request lifecycle and database diagrams, route-to-code map, library guide, and a concise code-level walkthrough of each module.

## Directory Structure

```text
nirf-fetcher/
├── app.py                  # FastAPI routes, lifespan startup cleanup, HTMX endpoints
├── searcher.py             # 3-tier ddgs search, streaming httpx downloads, metadata.json
├── parser.py               # Salary parser, Page-1 scorer, cross-page pdfplumber extractor
├── calculator.py           # Pure Python underwriting math & risk-tier constants
├── db.py                   # SQLite schema, PRAGMA foreign_keys, CRUD, allowlisted sort, CSV
├── requirements.txt        # Pinned runtime dependencies
├── requirements-dev.txt    # Pinned dev dependencies (pytest)
├── templates/
│   ├── base.html           # Layout, navbar, Tailwind Play CDN & HTMX CDN imports
│   ├── index.html          # Lookup form + collapsible manual PDF upload / URL fallback
│   ├── confirm.html        # Split-screen PDF iframe + editable metadata & 3-year table
│   ├── records.html        # Saved evaluations dashboard, filters, modal & CSV export link
│   └── partials/
│       ├── metrics_card.html   # HTMX fragment swapped by POST /recalculate
│       └── record_detail.html  # HTMX fragment loaded into modal by GET /records/{id}
├── tests/
│   ├── fixtures/sample_dcs.json  # Sanitized DCS text & table fixtures for offline tests
│   ├── test_calculator.py        # Formula, weight normalization & edge-case tests
│   ├── test_parser.py            # Salary, scoring, cross-page & multi-program tests
│   └── test_searcher_security.py # Domain badge, SSRF/redirect, active-content & header tests
├── docs/                   # User, internals, and tuning guides
├── temp_pdfs/              # Ephemeral candidate PDFs + metadata.json per session UUID
└── nirf_records.db         # Single-file SQLite DB (auto-created on first server start)
```

## End-to-End Request Lifecycle

```mermaid
flowchart TD
    A["User submits form on /"] --> B["POST /search (app.py)"]
    B --> C["search_pdf_candidates (searcher.py)<br/>3-tier ddgs queries"]
    C -->|0 URLs or error| M["Render index.html with error banner<br/>+ expanded manual upload/URL section"]
    C -->|Candidate URLs| D["download_candidates (searcher.py)<br/>Concurrent streaming httpx, 35 MB cap,<br/>strict %PDF- header check"]
    D --> E["score_candidate (parser.py)<br/>Page-1 header isolation + rapidfuzz + regex"]
    E --> F["Write temp_pdfs/{session_id}/metadata.json"]
    F --> G["extract_placement_data (parser.py)<br/>Cross-page bbox-aware pdfplumber parsing"]
    G --> H["calculate_metrics (calculator.py)<br/>Per-metric weight normalization & risk tier"]
    H --> I["Render confirm.html<br/>iframe (/temp-pdf/...) + editable form"]
    I -->|Edit any cell| J["POST /recalculate (HTMX)<br/>Defensive str parsing -> metrics_card.html"]
    J --> I
    I -->|Confirm & Save| K["POST /confirm (app.py)<br/>Authoritative metadata.json URL + duplicate check"]
    K --> L["save_evaluation / replace_evaluation (db.py)<br/>SQLite PRAGMA foreign_keys = ON"]
    L --> N["delete_session temp_pdfs/{session_id}/<br/>Redirect 303 -> /records"]
```

## Database Schema (ER Diagram)

```mermaid
erDiagram
    evaluations ||--o{ yearly_placements : "has (ON DELETE CASCADE)"
    evaluations {
        INTEGER id PK
        TEXT institute_id
        TEXT college_name
        TEXT state
        TEXT category
        TEXT program
        INTEGER nirf_year
        TEXT source_pdf_url
        REAL adj_placement_rate
        REAL completion_rate
        REAL weighted_median_salary
        REAL probable_income
        TEXT risk_tier
        TEXT notes
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }
    yearly_placements {
        INTEGER id PK
        INTEGER evaluation_id FK
        TEXT academic_year "UNIQUE per evaluation_id"
        INTEGER intake
        INTEGER lateral_entry
        INTEGER graduated
        INTEGER placed
        REAL median_salary_inr
        INTEGER higher_studies
    }
```

*An index (`idx_evaluations_lookup`) covers `(institute_id, category, program, nirf_year)` for fast duplicate detection.*

## Route-to-Code Map (`app.py`)

| Method & Route | Purpose | Key Calls |
| --- | --- | --- |
| `GET /` | Lookup form + manual fallback | `_render_index()` |
| `POST /search` | Live search, download, score, preview #1 | `search_pdf_candidates()`, `download_candidates()`, `_score_and_sort_candidates()`, `write_session_metadata()`, `extract_placement_data()`, `find_duplicate()` |
| `POST /upload` | Manual PDF file upload or direct `http`/`https` URL | `save_uploaded_pdf()` or `download_single_pdf()`, `score_candidate()`, `extract_placement_data()` |
| `GET /candidate/{session_id}/{index}` | Switch active candidate tab | `read_session_metadata()`, `resolve_temp_pdf_path()`, `extract_placement_data()` |
| `GET /temp-pdf/{session_id}/{filename}` | Serve temp PDF inline (`nosniff`, `no-store`) for `<iframe>` | `resolve_temp_pdf_path()` → `FileResponse` |
| `POST /recalculate` | HTMX live metrics & warnings swap | `_parse_yearly_form()`, `calculate_metrics()` → `partials/metrics_card.html` |
| `POST /confirm` | Validate, duplicate-check, save, clean temp files | `read_session_metadata()`, `_parse_yearly_form()`, `find_duplicate()`, `save_evaluation()` / `replace_evaluation()`, `delete_session()` |
| `POST /cancel/{session_id}` | Discard session temp files | `validate_session_id()`, `delete_session()` |
| `GET /records` | Filterable, sortable dashboard | `list_evaluations()`, `list_filter_options()` |
| `GET /records/export` | Wide-format CSV download (registered before `/{record_id}`) | `export_csv()` → `StreamingResponse` |
| `GET /records/{record_id}` | Modal 3-year breakdown partial | `get_evaluation()` → `partials/record_detail.html` |
| `DELETE /records/{record_id}` | Delete record + cascade yearly rows | `delete_evaluation()` |

## Concise Code-Level Walkthrough

### 1. Live Search & Safe Downloads — [searcher.py](../searcher.py)

- **`build_queries()`** emits 3 tiers in order: quoted exact DCS search → unquoted `filetype:pdf` → `site:nirfindia.org`. `search_pdf_candidates()` stops before fallback tiers once at least 2 `.pdf` URLs are found, and catches `ddgs` errors cleanly so `app.py` can expand the manual upload tab.
- **`_stream_download()`** disables automatic redirects (`follow_redirects=False`) and follows up to `MAX_REDIRECTS = 5` hops manually, calling **`assert_public_url()`** before **every** request to block `http`/`https`-invalid schemes, `localhost`, private, loopback, link-local, multicast, unspecified, and reserved IPs (preventing SSRF directly or via redirect). It also enforces the **35 MB** size cap, strict **`%PDF-`** magic bytes in the first 1024 bytes, and a **best-effort active-content scan** (`find_active_pdf_content()`) rejecting raw PDF markers `/JavaScript`, `/JS`, `/Launch`, and `/EmbeddedFile` (deleting the file immediately on failure). TLS errors (`verify=True`) surface a hint to download manually instead of disabling certificate verification.
- **`is_official_domain()`** classifies the final served URL as **Official domain** (`nirfindia.org` or `.gov.in`, `.nic.in`, `.ac.in`, `.edu.in`) or **Third-party domain** — used solely for a trust badge in `confirm.html` (**domains are not restricted/blocked**).
- **`save_uploaded_pdf()`** applies the same 35 MB cap, `%PDF-` header check, and active-content scan to manually uploaded files.
- **Response headers on `GET /temp-pdf/{session_id}/{filename}`:** sends `X-Content-Type-Options: nosniff` and `Cache-Control: no-store` alongside `Content-Disposition: inline`.
- **Honest limits:** No antivirus engine runs, and the regex active-content scan is a lightweight heuristic (not full decompressed-stream inspection). Keep your browser updated and avoid clicking links inside third-party PDFs.
- **`resolve_temp_pdf_path()`** prevents path traversal with three layers:

```python
def resolve_temp_pdf_path(session_id: str, filename: str, base_dir: Path = TEMP_PDF_DIR) -> Path:
    if not ALLOWED_FILENAME_RE.fullmatch(filename or ""):  # ^(cand_\d+|upload)\.pdf$
        raise ValueError("Invalid filename.")
    session_dir = get_session_dir(session_id, base_dir=base_dir)  # validates uuid.UUID
    resolved = (session_dir / filename).resolve()
    if resolved.parent.parent != base_dir.resolve():
        raise ValueError("Path escapes temp_pdfs directory.")
    return resolved
```

- **`write_session_metadata()` / `read_session_metadata()`** persist candidate URLs, scores, and `is_scanned` flags to `temp_pdfs/{session_id}/metadata.json` so `uvicorn --reload` doesn't wipe session state and `POST /confirm` never trusts a spoofable hidden URL input.

### 2. Candidate Scoring & Cross-Page Parsing — [parser.py](../parser.py)

- **`parse_salary()`** strips newlines, parenthetical words (`(Ten Lakh)`), `₹`/`Rs.`/`INR`, commas, and `/-`, and converts `NIL`/`NA`/`-`/blank strings to `None` (distinguishing missing data from `0`).
- **`score_page1_text()`** scores candidates `0–100` across four deterministic buckets: `+30` DCS header, `+25` category word match, `+20` regex NIRF header year (`NIRF\s*['’]?\s*{year}\b`), and `0–25` `rapidfuzz.fuzz.token_set_ratio` against the **isolated Institute Name line** from `extract_institute_name()` (or boilerplate-stripped first 800 characters if unlabeled).
- **`_collect_pdf_pages_with_table_context()`** calls `pdfplumber`'s `page.find_tables()`, sorts tables top-to-bottom, and crops the vertical slice right above each table (`context_text`). That lets **`extract_placement_data_from_pages()`** bind separate headings to multiple tables on the same page (e.g., `UG [4 Years]` vs. `PG [2 Years]`) while carrying `last_col_map` and `current_program` across page breaks.
- **`_detect_columns()`** locates column indices by header keywords (`"admitted in the year"`, `"lateral entry"`, `"graduating"`, `"placed"`, `"median salary"`, `"higher studies"`), falling back to standard 10-col (Engineering UG with lateral entry), 8-col (PG/Management), and 7-col positional mappings.
- If `is_scanned` (`< 50` chars on Page 1) or no matching table is found, `extract_placement_data()` returns 3 blank editable rows with a warning so the user can transcribe beside the PDF.

### 3. Underwriting Math — [calculator.py](../calculator.py)

`calculate_metrics()` sorts rows newest-to-oldest, then computes per-year ratios and aggregates each metric independently:

```python
cohort = (intake_safe or 0) + lateral_safe          # UG Eng lateral entry included
eligible_pool = max(graduated_safe - higher_safe, 0)

# Capped at 1.0 for probable_income safety; emits a warning whenever raw ratio > 1.0.
year_adj_placement_rate = min(placed_safe / eligible_pool, 1.0) if eligible_pool > 0 else None
year_completion_rate = min(graduated_safe / cohort, 1.0) if cohort > 0 else None
```

- **`_weighted_average()`** pairs values with `YEAR_WEIGHTS = (0.50, 0.30, 0.20)` and **re-normalizes weights over only the valid values for each metric** (for salary, only values `> 0`), so a blank salary row never drags down `weighted_median_salary` with a fake `0`.
- **`probable_income`** is `adj_placement_rate * weighted_median_salary` (or `None` if either is missing).
- **`determine_risk_tier()`** returns `Insufficient Data` when either rate is `None`, else classifies `Low Risk` / `Moderate Risk` / `High Risk` using placement and completion thresholds only (not salary).

### 4. SQLite Persistence — [db.py](../db.py)

- **`get_connection()`** enables `sqlite3.Row` and runs `PRAGMA foreign_keys = ON;` on **every** connection (SQLite leaves cascades disabled otherwise).
- **`save_evaluation()` / `replace_evaluation()`** insert or update the parent `evaluations` row and replace `yearly_placements` rows inside a single transaction, enforcing `UNIQUE(evaluation_id, academic_year)`.
- **`list_evaluations()`** uses parameterized `WHERE` clauses plus `SORT_ALLOWLIST.get(sort_key, SORT_ALLOWLIST["created_desc"])` so user-supplied `sort` values can never inject SQL.
- **`export_csv()`** fetches yearly rows in one batch query (`_fetch_yearly_for_ids()`), outputs 1 wide row per evaluation (`SUMMARY_CSV_FIELDS` + `y1_*..y3_*`), and passes every cell through `_sanitize_csv_cell()` to prefix string values starting with `=`, `+`, `-`, `@`, `\t`, or `\r` with `'`.

### 5. Web Layer & HTMX Wiring — [app.py](../app.py)

- **`lifespan()`** runs `init_db()` and `cleanup_old_sessions()` at startup (replacing deprecated `@app.on_event("startup")`), while `/search` and `/upload` also call `cleanup_old_sessions()` lazily.
- Blocking calls (`search_pdf_candidates`, `score_candidate`, `extract_placement_data`) run inside `await asyncio.to_thread(...)` so concurrent `httpx` downloads and other requests never stall the event loop.
- **`POST /recalculate`** reads every field from `await request.form()` via `_parse_yearly_form()` as strings — clearing a cell or typing `"abc"` mid-edit returns `200` with updated metrics and a warning rather than FastAPI HTTP `422`.
- **`POST /confirm`** reads `source_pdf_url` strictly from `metadata.json`, checks for duplicate `(institute_id, category, program, nirf_year)` (returning `409` with the duplicate-choice banner if the user hasn't picked `replace` or `new`), writes to SQLite, deletes `temp_pdfs/{session_id}/`, and redirects `303` to `/records`.
- Custom Jinja filters registered on `templates.env.filters`: `pct`, `inr` (Indian lakh/crore grouping), `num`, and `risk_badge`.

## Library Summary

| Library | Exact Role |
| --- | --- |
| `fastapi` / `uvicorn` | Routing, `lifespan`, form handling, ASGI local server (`localhost:8000`) |
| `jinja2` + HTMX (CDN) | Server-rendered HTML + partial swaps for `/recalculate`, modal details, and row delete |
| `ddgs` | Keyless live DuckDuckGo search queries |
| `httpx` | Async concurrent streaming PDF downloads with strict TLS (`verify=True`) |
| `pdfplumber` | Page-1 text extraction and bbox-aware table extraction |
| `rapidfuzz` | Token-set fuzzy matching on the isolated college name |
| `sqlite3` (stdlib) | Embedded single-file relational storage (`nirf_records.db`) |
| `pytest` (dev) | Offline unit test runner under `tests/` |
