# What, Why, and How — User & Design Guide

## What Problem This Solves

To evaluate student loan viability for Indian Engineering and Management colleges, underwriters need standardized multi-year placement outcomes from official **NIRF Data Capturing System (DCS)** PDFs — specifically first-year admitted intake, lateral entry (for Engineering UG), minimum-time graduates, students placed, median salary, and students opting for higher studies.

Because those PDFs are scattered across individual college websites and formatted with merged headers and noisy salary strings (e.g., `1000000\n(Ten Lakh)` or `₹8,50,000.00`), manual lookup and spreadsheet transcription is slow and error-prone. This app automates live discovery, ranks candidate PDFs, extracts the 3-year table, computes deterministic risk and probable-income metrics, and displays everything side-by-side with the PDF so a human confirms every saved record.

## Why It Was Built This Way

| Decision | Rationale |
| --- | --- |
| **Deterministic Python (no LLM)** | Zero API keys, zero runtime cost, predictable math, and auditable rules. |
| **Human-in-the-loop verification** | College PDFs vary in layout or can be scanned images. Viewing the PDF beside editable fields eliminates silent extraction errors. |
| **No lookup caching** | Every search hits the live web so newly published NIRF revisions are picked up immediately. |
| **FastAPI + Jinja2 + HTMX** | Delivers live metric recalculation, candidate switching, and modal breakdowns without Node.js, React, or a frontend build step. |
| **Single-file SQLite (`nirf_records.db`)** | Zero external database server to install or run; easy to back up or inspect. |
| **Local browser UI** | Your browser already includes a fast PDF viewer (`<iframe>`), making side-by-side verification much simpler than a CLI or desktop GUI toolkit. |

*Note on CDN assets:* While no cloud APIs or AI services are used, Tailwind CSS and HTMX load from public CDNs (`cdn.tailwindcss.com` and `unpkg.com`). If you ever need fully offline manual-PDF styling, those two scripts can be downloaded into a local `static/` folder.

## How to Use the App (Step-by-Step)

### 1. Start the App
From `nirf-fetcher/`:
```bash
.venv/bin/uvicorn app:app --reload
```
Open `http://localhost:8000` in Chrome, Edge, or Firefox.

### 2. Search for a College
On the **New Evaluation** page (`/`):
1. Enter the **College Name** (required).
2. Select **Category** (`Engineering` or `Management`).
3. Select **Program** (`UG 4Y`, `UG 5Y`, `PG 2Y`, `PG 3Y`, or `Integrated 5Y`).
4. Adjust **NIRF Year** (defaults dynamically to the current calendar year).
5. Optionally enter **State** to narrow search results.
6. Click **Search Live & Fetch PDFs**.

A spinner displays while the app searches via `ddgs`, downloads up to 5 valid PDFs concurrently, scores Page 1 of each, and opens the verification screen with the highest-scoring candidate active.

### 3. Manual PDF Upload / Direct URL Fallback
If live search is rate-limited, returns no valid PDFs, or a college website has a broken TLS certificate:
- The **Already have the PDF? Upload or Paste URL** section automatically expands on search failure (you can also click it anytime).
- Either upload a local `.pdf` file (max 35 MB) **or** paste an `http://` / `https://` direct PDF URL.
- Click **Parse PDF & Continue**.

### 4. Verify & Edit Side-by-Side (`/confirm`)
- **Left column (PDF preview):**
  - Switch between downloaded candidates using the top tabs (each shows its `0–100` match score and a `Scanned` badge if Page 1 has `< 50` text characters).
  - *Note:* Switching candidates re-parses that PDF and discards unsaved edits on the current candidate.
  - Inspect the original source URL link and its **Official domain** (`nirfindia.org`, `.gov.in`, `.nic.in`, `.ac.in`, `.edu.in`) vs. **Third-party domain** badge (third-party links are allowed so genuine private colleges still work — just review them carefully before relying on them), or expand skipped-link warnings if any URLs failed validation.
  - For safety, downloads and uploads automatically enforce strict `%PDF-` headers, a 35 MB cap, strict TLS verification, public-IP-only requests/redirects (blocking `localhost` and private/LAN IPs), and a best-effort check rejecting PDFs containing `/JavaScript`, `/JS`, `/Launch`, or `/EmbeddedFile` markers. *(This is lightweight protection, not full antivirus scanning — avoid clicking links inside untrusted PDFs.)*
- **Right column (editable form & live metrics):**
  - Review or edit College Name, Institute ID (e.g., `IR-E-U-0456`), State, Category, Program Header, NIRF Year, and Notes.
  - Review the 3-year placement table:
    - **Admitted Intake:** First-year students *admitted* in that cohort (not sanctioned intake).
    - **Lateral Entry:** Students admitted via lateral entry (highlighted for Engineering UG; defaults to `0` for PG/Management).
    - Editing or temporarily clearing any cell triggers HTMX live recalculation (`POST /recalculate`) after 250 ms without reloading the page.
  - Review the **Live Underwriting Metrics** card: Adjusted Placement Rate, Completion Rate, Weighted Median Salary, Probable Income, Placement/Completion Risk Tier, per-year Cohort/Eligible Pool breakdown, and any non-blocking amber warnings or sky-blue info notes.
  - **Duplicate record warning:** If SQLite already contains an evaluation for the same `(institute_id, category, program, nirf_year)`, choose **Replace existing record** or **Save as a new separate record**.
  - Click **Confirm & Save** (saves to SQLite, deletes temporary PDFs for that session, and redirects to `/records`), or **Cancel & Discard Temp PDFs** to abort cleanly.

### 5. Search, Filter, Inspect, Delete & Export (`/records`)
- Filter saved evaluations by keyword (college name, Institute ID, or state), **Category**, **Year**, **State**, and **Risk Tier**.
- Sort using the dropdown (newest/oldest saved, college A–Z/Z–A, year, placement rate, completion rate, median salary, or probable income).
- Click **Details** on any row to open a modal showing the full 3-year placement breakdown, notes, UTC timestamps, and source PDF link.
- Click **Delete** to remove a record (cascades automatically to its yearly rows in SQLite).
- Click **Export CSV (Wide)** to download the currently filtered records as a spreadsheet-friendly CSV (`1` row per evaluation with `y1_*`, `y2_*`, `y3_*` columns).

*(In-place editing of saved records is deferred to a future v1.1 enhancement; in v1, update an existing evaluation by re-running it and picking **Replace existing record**, or delete and re-create.)*
