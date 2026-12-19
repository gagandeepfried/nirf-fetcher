# NIRF College Financing Evaluator

A simple, private tool that runs on your own computer to help you check **official NIRF placement reports** for Indian Engineering and Management colleges when evaluating student loans.

You type a college name, and the app searches the web for its official NIRF PDF, shows the PDF on the left side of your browser with the extracted numbers on the right so you can double-check them, calculates key income and risk metrics automatically, and saves confirmed evaluations locally for later search and spreadsheet export.

- **Private & local:** Runs only on your machine — nothing is uploaded to any cloud service or AI API.
- **Doesn't run in the background:** It only runs while your terminal window has it started.
- **No AI guesswork:** All math is fixed, repeatable, and verified by you before saving.

---

## Start & Stop the App

Once first-time setup is done (see [First-Time Setup](#first-time-setup) below):

- **Start:** Open a terminal in this folder (`nirf-fetcher`) and run:
  ```bash
  .venv/bin/uvicorn app:app
  ```
  Then open **`http://localhost:8000`** in Chrome, Edge, or Firefox. *(If you use WSL on Windows, `localhost:8000` works directly in your Windows browser.)*
- **Stop:** Go back to that terminal window and press **`Ctrl + C`** (or close the terminal). All saved records stay safely on disk.

---

## How to Use It (Step by Step)

### Step 1: Look up a college (`New Evaluation`)
1. Enter the **College Name** (required).
2. Pick **Category** (`Engineering` or `Management`) and **Program** (`UG 4Y`, `UG 5Y`, `PG 2Y`, `PG 3Y`, or `Integrated 5Y`).
3. Confirm the **NIRF Year** (defaults to the current year) and optionally add a **State** to sharpen search results.
4. Click **Search Live & Fetch PDFs**.

A spinner runs while the app searches live, downloads up to 5 matching PDFs, and opens the best match first.

> **Can't find the PDF or search failed?** The **Already have the PDF? Upload or Paste URL** box opens automatically if search returns nothing or hits a rate limit (you can also click it anytime). Either upload a `.pdf` file from your computer (up to 35 MB) or paste a direct `http://` / `https://` PDF link.

### Step 2: Check the PDF and numbers side-by-side
- **Left side — Source PDF:**
  - Use the top tabs (`Candidate 1`, `Candidate 2`, …) to switch between downloaded PDFs. Each shows a match score out of `100` (and a **Scanned** tag if the PDF is image-only and needs manual typing). *Switching candidates discards unsaved edits.*
  - Check the badge next to the source link:
    - **Official domain** (`nirfindia.org`, `.gov.in`, `.nic.in`, `.ac.in`, `.edu.in`)
    - **Third-party domain** (still allowed because some genuine colleges host PDFs elsewhere — just double-check the source link before trusting it)
- **Right side — Editable data & live numbers:**
  - Fix any college detail (name, Institute ID like `IR-E-U-0456`, state, category, program, year) or add optional **Notes**.
  - Check the 3-year table against the PDF on the left:
    - **Admitted Intake** = first-year students *admitted* (not sanctioned seats).
    - **Lateral Entry** = students admitted via lateral entry (highlighted for Engineering UG; leave at `0` for PG/Management).
  - As you edit (or temporarily clear) any number, the **Live Underwriting Metrics** card updates automatically.
  - Check any amber **Warnings** (for example, if `placed + higher studies` is larger than `graduated`) or blue **Info** notes before saving.
  - If the app spots an already-saved record for the same college ID, category, program, and year, choose whether to **Replace existing record** or **Save as a new separate record**.
  - Click **Confirm & Save** when everything looks right (or **Cancel & Discard Temp PDFs** to walk away without saving).

### Step 3: Search past evaluations & export for reports (`Saved Records`)
Open **Saved Records** (`http://localhost:8000/records`) to review everything you've saved:
- **Search & filter** stored records by college name, Institute ID, or state, plus **Category**, **Year**, **State**, **Risk Tier**, and **Sort** order.
- Click **Details** on any row to see its full 3-year breakdown, notes, timestamps, and source PDF link.
- Click **Delete** to permanently remove a record.
- Click **Export CSV (Wide)** to download the currently filtered rows for Excel, Google Sheets, or report building (one row per saved college/program/year, with `y1_*`, `y2_*`, `y3_*` columns).

*(Note: searching on the home page always fetches fresh PDFs from the web — to look up already-saved colleges, use **Saved Records**.)*

---

## What the Numbers & Risk Labels Mean

Each year (newest to oldest) uses these rules:
- **Cohort** = `Admitted Intake + Lateral Entry`
- **Eligible Pool** = `max(Graduated − Higher Studies, 0)` *(students who went for higher studies are excluded from placement rate)*
- **Adjusted Placement Rate** = `Placed ÷ Eligible Pool` *(capped at `100%`; excluded with an info note if Eligible Pool is `0`)*
- **Completion Rate** = `Graduated ÷ Cohort` *(capped at `100%`)*

Across up to 3 years, the app averages each metric with weights **`50%` latest year, `30%` previous year, `20%` oldest year**. Missing years (or blank/`0` salaries) are skipped and the remaining weights are re-scaled to total `100%` automatically.

- **Probable Income** = `Adjusted Placement Rate × Weighted Median Salary`
- **Risk Tier** *(based on placement & completion rates only — salary is not factored into the badge)*:
  - **Low Risk:** Placement `>= 75%` **and** Completion `>= 85%`
  - **Moderate Risk:** Placement `>= 50%` **and** Completion `>= 70%`
  - **High Risk:** Below Moderate thresholds
  - **Insufficient Data:** Placement or completion rate is missing

---

## Where Your Data Lives & Everyday Safety

- **Saved evaluations:** Stored in a single file named **`nirf_records.db`** right inside this folder (auto-created the first time you start the app). Copy that file anytime to make a backup.
- **Temporary PDFs:** Downloaded PDFs live briefly inside **`temp_pdfs/`**, are deleted automatically when you click **Confirm & Save** or **Cancel**, and any abandoned folders older than 2 hours are cleaned up automatically.
- **Download safety:** Only `http://` / `https://` public-internet URLs (and redirect hops) are allowed; files must be under **35 MB**, start with real **`%PDF-`** bytes, pass strict HTTPS certificate checks, and pass a basic scan rejecting `/JavaScript`, `/JS`, `/Launch`, and `/EmbeddedFile` markers. Preview PDFs are served with `X-Content-Type-Options: nosniff` and `Cache-Control: no-store`. *(Note: this is not a full antivirus scan — keep your browser updated and avoid clicking links inside third-party PDFs.)*

---

## Developer & Technical Reference

### First-Time Setup
Requires **Python 3.10+** (tested on Python `3.12.3` in Ubuntu 24.04 / WSL2; on Ubuntu/WSL, install `python3-venv` first if missing, and optionally `sqlite3` CLI):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

Pinned runtime packages are in [requirements.txt](requirements.txt) (`fastapi==0.168.3`, `uvicorn[standard]==0.58.0`, `jinja2==3.1.6`, `python-multipart==0.0.37`, `ddgs==9.16.1`, `httpx==0.29.0`, `pdfplumber==0.11.11`, `rapidfuzz==4.0.1`); `pytest==9.2.0` is in [requirements-dev.txt](requirements-dev.txt). *(Tailwind CSS and HTMX load from public CDNs, so full styling expects internet access.)*

Use `--reload` while developing so edits restart the server automatically:
```bash
.venv/bin/uvicorn app:app --reload
```

### Running Tests
```bash
.venv/bin/python -m pytest -v tests
```
All tests under `tests/` run offline against deterministic fixtures in `tests/fixtures/`.

### Inspecting the Raw SQLite Database
`nirf_records.db` contains two tables: `evaluations` and `yearly_placements` (linked with `ON DELETE CASCADE`):

```bash
sqlite3 nirf_records.db
```
```sql
.tables
.schema
.headers on
.mode column
SELECT id, college_name, nirf_year, probable_income, risk_tier FROM evaluations;
SELECT * FROM yearly_placements;
.quit
```

You can also open `nirf_records.db` directly in a desktop SQLite viewer such as *DB Browser for SQLite*.

### Deeper Documentation
- [What, Why, and How Guide](docs/WHAT_WHY_HOW.md) — Design rationale and tradeoffs (why deterministic Python, SQLite, HTMX, etc.).
- [Internals Guide](docs/INTERNALS_GUIDE.md) — Directory tree, Mermaid lifecycle & ER diagrams, route map, code-level walkthrough, and safety details.
- [Tuning Guide](docs/TUNING_GUIDE.md) — Adjusting underwriting formulas, risk cutoffs, adding DB fields, tuning PDF scoring, and updating tests.
