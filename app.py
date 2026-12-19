"""FastAPI web application for the NIRF College Financing Evaluator."""

from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from calculator import (
    RISK_HIGH,
    RISK_INSUFFICIENT,
    RISK_LOW,
    RISK_MODERATE,
    calculate_metrics,
)
from db import (
    SORT_ALLOWLIST,
    delete_evaluation,
    export_csv,
    find_duplicate,
    get_evaluation,
    init_db,
    list_evaluations,
    list_filter_options,
    replace_evaluation,
    save_evaluation,
)
from parser import (
    PROGRAM_HEADER_MAP,
    blank_placement_rows,
    canonical_program_header,
    extract_placement_data,
    parse_salary,
    score_candidate,
)
from searcher import (
    MAX_DOWNLOAD_BYTES,
    cleanup_old_sessions,
    delete_session,
    download_candidates,
    download_single_pdf,
    get_session_dir,
    is_official_domain,
    read_session_metadata,
    resolve_temp_pdf_path,
    save_uploaded_pdf,
    search_pdf_candidates,
    validate_pdf_url,
    validate_session_id,
    write_session_metadata,
)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"

DEFAULT_NIRF_YEAR = date.today().year
CATEGORIES = ("Engineering", "Management")
PROGRAM_OPTIONS = list(PROGRAM_HEADER_MAP.items())
RISK_TIERS = (RISK_LOW, RISK_MODERATE, RISK_HIGH, RISK_INSUFFICIENT)
SORT_LABELS: list[tuple[str, str]] = [
    ("created_desc", "Newest Saved"),
    ("created_asc", "Oldest Saved"),
    ("college_asc", "College Name (A–Z)"),
    ("college_desc", "College Name (Z–A)"),
    ("year_desc", "NIRF Year (Newest)"),
    ("year_asc", "NIRF Year (Oldest)"),
    ("placement_desc", "Adj. Placement (High–Low)"),
    ("placement_asc", "Adj. Placement (Low–High)"),
    ("completion_desc", "Completion Rate (High–Low)"),
    ("completion_asc", "Completion Rate (Low–High)"),
    ("salary_desc", "Median Salary (High–Low)"),
    ("salary_asc", "Median Salary (Low–High)"),
    ("probable_desc", "Probable Income (High–Low)"),
    ("probable_asc", "Probable Income (Low–High)"),
]


def _format_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%"


def _format_inr(value: float | int | None) -> str:
    if value is None:
        return "—"
    rounded = int(round(float(value)))
    sign = "-" if rounded < 0 else ""
    digits = str(abs(rounded))
    if len(digits) <= 3:
        return f"{sign}₹{digits}"
    last_three = digits[-3:]
    rest = digits[:-3]
    groups: list[str] = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    groups.reverse()
    return f"{sign}₹{','.join(groups)},{last_three}"


def _format_input_num(value: float | int | None) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _risk_badge_class(tier: str | None) -> str:
    if tier == RISK_LOW:
        return "bg-emerald-100 text-emerald-800 border-emerald-200"
    if tier == RISK_MODERATE:
        return "bg-amber-100 text-amber-800 border-amber-200"
    if tier == RISK_HIGH:
        return "bg-rose-100 text-rose-800 border-rose-200"
    return "bg-slate-100 text-slate-700 border-slate-200"


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["pct"] = _format_pct
templates.env.filters["inr"] = _format_inr
templates.env.filters["num"] = _format_input_num
templates.env.filters["risk_badge"] = _risk_badge_class


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize SQLite schema and prune stale temp PDF folders on startup."""
    init_db()
    cleanup_old_sessions()
    yield


app = FastAPI(title="NIRF College Financing Evaluator", lifespan=lifespan)


def _parse_int_field(raw: str, label: str) -> tuple[int | None, str | None]:
    text = (raw or "").strip().replace(",", "")
    if not text:
        return None, None
    try:
        return int(round(float(text))), None
    except ValueError:
        return None, f"{label}: '{raw}' is not a valid number."


def _parse_salary_field(raw: str, label: str) -> tuple[float | None, str | None]:
    text = (raw or "").strip()
    if not text:
        return None, None
    parsed = parse_salary(text)
    if parsed is None:
        # Check if user explicitly entered NIL/NA vs typo.
        if text.lower() in {"nil", "na", "n/a", "none", "-", "--"}:
            return None, None
        return None, f"{label}: '{raw}' is not a valid salary amount."
    return parsed, None


def _parse_yearly_form(form: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Defensively parse 3 indexed yearly placement rows from form data as strings."""
    rows: list[dict[str, Any]] = []
    parse_warnings: list[str] = []

    for idx in range(3):
        year_str = str(form.get(f"academic_year_{idx}", "") or "").strip()
        row_label = year_str or f"Row {idx + 1}"

        intake, err = _parse_int_field(
            str(form.get(f"intake_{idx}", "") or ""), f"{row_label} intake"
        )
        if err:
            parse_warnings.append(err)

        lateral, err = _parse_int_field(
            str(form.get(f"lateral_entry_{idx}", "") or ""), f"{row_label} lateral entry"
        )
        if err:
            parse_warnings.append(err)

        graduated, err = _parse_int_field(
            str(form.get(f"graduated_{idx}", "") or ""), f"{row_label} graduated"
        )
        if err:
            parse_warnings.append(err)

        placed, err = _parse_int_field(
            str(form.get(f"placed_{idx}", "") or ""), f"{row_label} placed"
        )
        if err:
            parse_warnings.append(err)

        salary, err = _parse_salary_field(
            str(form.get(f"median_salary_inr_{idx}", "") or ""),
            f"{row_label} median salary",
        )
        if err:
            parse_warnings.append(err)

        higher, err = _parse_int_field(
            str(form.get(f"higher_studies_{idx}", "") or ""),
            f"{row_label} higher studies",
        )
        if err:
            parse_warnings.append(err)

        rows.append(
            {
                "academic_year": year_str,
                "intake": intake,
                "lateral_entry": 0 if lateral is None else lateral,
                "graduated": graduated,
                "placed": placed,
                "median_salary_inr": salary,
                "higher_studies": higher,
            }
        )

    return rows, parse_warnings


def _pad_rows_to_three(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    padded = list(rows[:3])
    if len(padded) < 3:
        padded.extend(blank_placement_rows(3 - len(padded)))
    return padded


def _score_and_sort_candidates(
    downloaded: list[dict[str, Any]],
    college_name: str,
    category: str,
    year: int,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for item in downloaded:
        scored = score_candidate(item["path"], college_name, category, year)
        candidates.append(
            {
                "filename": item["filename"],
                "source_pdf_url": item["url"],
                "is_official": is_official_domain(item["url"]),
                "size_bytes": item["size_bytes"],
                "score": scored["score"],
                "score_breakdown": scored["score_breakdown"],
                "institute_id": scored["institute_id"],
                "extracted_name": scored["extracted_name"],
                "is_scanned": scored["is_scanned"],
            }
        )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates


def _render_index(
    request: Request,
    *,
    error: str | None = None,
    warnings: list[str] | None = None,
    expand_manual: bool = False,
    form_values: dict[str, Any] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    values = {
        "college_name": "",
        "category": "Engineering",
        "program": "UG 4Y",
        "nirf_year": DEFAULT_NIRF_YEAR,
        "state": "",
        "pdf_url": "",
    }
    if form_values:
        values.update(form_values)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "error": error,
            "warnings": warnings or [],
            "expand_manual": expand_manual,
            "form_values": values,
            "categories": CATEGORIES,
            "program_options": PROGRAM_OPTIONS,
            "default_year": DEFAULT_NIRF_YEAR,
        },
        status_code=status_code,
    )


def _render_confirm(
    request: Request,
    *,
    session_id: str,
    metadata: dict[str, Any],
    candidate_index: int,
    form_values: dict[str, Any],
    yearly_rows: list[dict[str, Any]],
    extra_warnings: list[str] | None = None,
    duplicate: dict[str, Any] | None = None,
    form_error: str | None = None,
    duplicate_prompt: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    candidates = metadata.get("candidates") or []
    active = candidates[candidate_index]
    metrics = calculate_metrics(yearly_rows)
    combined_warnings = list(extra_warnings or []) + list(metrics["warnings"])
    # Preserve order while deduplicating identical warning text.
    deduped_warnings = list(dict.fromkeys(combined_warnings))
    metrics["warnings"] = deduped_warnings

    canonical_prog = canonical_program_header(form_values.get("program", ""))
    is_eng_ug = (
        str(form_values.get("category", "")).lower() == "engineering"
        and canonical_prog.upper().startswith("UG")
    )

    return templates.TemplateResponse(
        request=request,
        name="confirm.html",
        context={
            "session_id": session_id,
            "candidates": candidates,
            "candidate_index": candidate_index,
            "active_candidate": active,
            "download_warnings": metadata.get("download_warnings") or [],
            "form_values": form_values,
            "yearly_rows": _pad_rows_to_three(yearly_rows),
            "metrics": metrics,
            "duplicate": duplicate,
            "duplicate_prompt": duplicate_prompt,
            "form_error": form_error,
            "categories": CATEGORIES,
            "program_options": PROGRAM_OPTIONS,
            "is_eng_ug": is_eng_ug,
        },
        status_code=status_code,
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Render the college lookup form with collapsible manual PDF upload/URL fallback."""
    return _render_index(request)


@app.post("/search", response_class=HTMLResponse)
async def search(
    request: Request,
    college_name: str = Form(...),
    category: str = Form("Engineering"),
    program: str = Form("UG 4Y"),
    nirf_year: str = Form(""),
    state: str = Form(""),
) -> HTMLResponse:
    """Run live 3-tier ddgs search, download PDFs concurrently, score, and preview #1."""
    cleanup_old_sessions()

    name = college_name.strip()
    cat = category if category in CATEGORIES else "Engineering"
    prog_canonical = canonical_program_header(program)
    state_clean = state.strip()
    try:
        year_int = int(nirf_year.strip()) if nirf_year.strip() else DEFAULT_NIRF_YEAR
    except ValueError:
        year_int = DEFAULT_NIRF_YEAR

    form_ctx = {
        "college_name": name,
        "category": cat,
        "program": program,
        "nirf_year": year_int,
        "state": state_clean,
    }
    if not name:
        return _render_index(
            request,
            error="Please enter a college name to search.",
            form_values=form_ctx,
            status_code=400,
        )

    search_result = await asyncio.to_thread(
        search_pdf_candidates, name, state_clean, cat, year_int
    )
    if not search_result["urls"]:
        err = (
            f"Live search failed ({search_result['error']}). "
            "Use Manual PDF Upload or paste a direct PDF URL below."
            if search_result["error"]
            else "No NIRF PDF candidates were found automatically. "
            "Try adjusting the name/year or upload the PDF directly below."
        )
        return _render_index(
            request,
            error=err,
            warnings=search_result["warnings"],
            expand_manual=True,
            form_values=form_ctx,
        )

    session_id = str(uuid.uuid4())
    dl_result = await download_candidates(search_result["urls"], session_id)
    if not dl_result["downloaded"]:
        delete_session(session_id)
        return _render_index(
            request,
            error=(
                "Candidate links were found, but none could be downloaded as valid PDFs "
                "(missing %PDF- header, blocked, or TLS error). "
                "Please download the PDF in your browser and upload it below."
            ),
            warnings=search_result["warnings"] + dl_result["warnings"],
            expand_manual=True,
            form_values=form_ctx,
        )

    candidates = await asyncio.to_thread(
        _score_and_sort_candidates, dl_result["downloaded"], name, cat, year_int
    )
    metadata = {
        "session_id": session_id,
        "query": form_ctx,
        "program_canonical": prog_canonical,
        "candidates": candidates,
        "download_warnings": dl_result["warnings"],
    }
    write_session_metadata(session_id, metadata)

    active = candidates[0]
    active_path = resolve_temp_pdf_path(session_id, active["filename"])
    extracted = await asyncio.to_thread(extract_placement_data, active_path, prog_canonical)

    confirm_values = {
        "college_name": active.get("extracted_name") or name,
        "institute_id": active.get("institute_id") or "",
        "state": state_clean,
        "category": cat,
        "program": prog_canonical,
        "nirf_year": year_int,
        "notes": "",
    }
    duplicate = find_duplicate(confirm_values["institute_id"], cat, prog_canonical, year_int)

    return _render_confirm(
        request,
        session_id=session_id,
        metadata=metadata,
        candidate_index=0,
        form_values=confirm_values,
        yearly_rows=extracted["rows"],
        extra_warnings=extracted["warnings"],
        duplicate=duplicate,
    )


@app.post("/upload", response_class=HTMLResponse)
async def upload(
    request: Request,
    college_name: str = Form(""),
    category: str = Form("Engineering"),
    program: str = Form("UG 4Y"),
    nirf_year: str = Form(""),
    state: str = Form(""),
    pdf_url: str = Form(""),
    pdf_file: UploadFile | None = File(None),
) -> HTMLResponse:
    """Handle manual PDF file upload or direct http/https PDF URL download."""
    cleanup_old_sessions()

    name = college_name.strip()
    cat = category if category in CATEGORIES else "Engineering"
    prog_canonical = canonical_program_header(program)
    state_clean = state.strip()
    url_clean = pdf_url.strip()
    try:
        year_int = int(nirf_year.strip()) if nirf_year.strip() else DEFAULT_NIRF_YEAR
    except ValueError:
        year_int = DEFAULT_NIRF_YEAR

    form_ctx = {
        "college_name": name,
        "category": cat,
        "program": program,
        "nirf_year": year_int,
        "state": state_clean,
        "pdf_url": url_clean,
    }

    has_file = pdf_file is not None and bool(pdf_file.filename)
    if not has_file and not url_clean:
        return _render_index(
            request,
            error="Please choose a PDF file to upload or paste a direct PDF URL.",
            expand_manual=True,
            form_values=form_ctx,
            status_code=400,
        )

    session_id = str(uuid.uuid4())
    source_label = "Manual Upload"
    dl_warnings: list[str] = []

    try:
        if has_file and pdf_file is not None:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = await pdf_file.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise ValueError("Uploaded PDF exceeds the 35 MB limit.")
                chunks.append(chunk)
            pdf_bytes = b"".join(chunks)
            pdf_path = save_uploaded_pdf(pdf_bytes, session_id)
            size_bytes = len(pdf_bytes)
        else:
            validate_pdf_url(url_clean)
            res = await download_single_pdf(url_clean, session_id)
            if not res["ok"]:
                raise ValueError(res["error"])
            pdf_path = Path(res["path"])
            size_bytes = res["size_bytes"]
            source_label = res["url"]
    except ValueError as exc:
        delete_session(session_id)
        return _render_index(
            request,
            error=str(exc),
            expand_manual=True,
            form_values=form_ctx,
            status_code=400,
        )

    scored = await asyncio.to_thread(score_candidate, pdf_path, name or "College", cat, year_int)
    extracted = await asyncio.to_thread(extract_placement_data, pdf_path, prog_canonical)

    candidate = {
        "filename": pdf_path.name,
        "source_pdf_url": source_label,
        "is_official": is_official_domain(source_label),
        "size_bytes": size_bytes,
        "score": scored["score"],
        "score_breakdown": scored["score_breakdown"],
        "institute_id": scored["institute_id"],
        "extracted_name": scored["extracted_name"],
        "is_scanned": scored["is_scanned"],
    }
    metadata = {
        "session_id": session_id,
        "query": form_ctx,
        "program_canonical": prog_canonical,
        "candidates": [candidate],
        "download_warnings": dl_warnings,
    }
    write_session_metadata(session_id, metadata)

    confirm_values = {
        "college_name": name or scored.get("extracted_name") or "",
        "institute_id": scored.get("institute_id") or "",
        "state": state_clean,
        "category": cat,
        "program": prog_canonical,
        "nirf_year": year_int,
        "notes": "",
    }
    duplicate = find_duplicate(confirm_values["institute_id"], cat, prog_canonical, year_int)

    return _render_confirm(
        request,
        session_id=session_id,
        metadata=metadata,
        candidate_index=0,
        form_values=confirm_values,
        yearly_rows=extracted["rows"],
        extra_warnings=extracted["warnings"],
        duplicate=duplicate,
    )


@app.get("/candidate/{session_id}/{index}", response_class=HTMLResponse)
async def switch_candidate(request: Request, session_id: str, index: int) -> HTMLResponse:
    """Switch active candidate PDF in confirm.html, re-parsing the selected file."""
    try:
        safe_id = validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid session ID.") from exc

    metadata = read_session_metadata(safe_id)
    if not metadata:
        raise HTTPException(status_code=404, detail="Session expired or not found.")

    candidates = metadata.get("candidates") or []
    if index < 0 or index >= len(candidates):
        raise HTTPException(status_code=404, detail="Candidate index out of range.")

    active = candidates[index]
    pdf_path = resolve_temp_pdf_path(safe_id, active["filename"])
    if not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="Candidate PDF file is no longer available.")

    query = metadata.get("query") or {}
    prog_canonical = metadata.get("program_canonical") or canonical_program_header(
        query.get("program", "UG 4Y")
    )
    extracted = await asyncio.to_thread(extract_placement_data, pdf_path, prog_canonical)

    confirm_values = {
        "college_name": active.get("extracted_name") or query.get("college_name", ""),
        "institute_id": active.get("institute_id") or "",
        "state": query.get("state", ""),
        "category": query.get("category", "Engineering"),
        "program": prog_canonical,
        "nirf_year": query.get("nirf_year", DEFAULT_NIRF_YEAR),
        "notes": "",
    }
    duplicate = find_duplicate(
        confirm_values["institute_id"],
        confirm_values["category"],
        prog_canonical,
        int(confirm_values["nirf_year"]),
    )

    return _render_confirm(
        request,
        session_id=safe_id,
        metadata=metadata,
        candidate_index=index,
        form_values=confirm_values,
        yearly_rows=extracted["rows"],
        extra_warnings=extracted["warnings"],
        duplicate=duplicate,
    )


@app.get("/temp-pdf/{session_id}/{filename}")
def serve_temp_pdf(session_id: str, filename: str) -> FileResponse:
    """Serve a temporary candidate PDF inline for the confirm.html iframe."""
    try:
        pdf_path = resolve_temp_pdf_path(session_id, filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="PDF not found.")

    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{pdf_path.name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@app.post("/recalculate", response_class=HTMLResponse)
async def recalculate(request: Request) -> HTMLResponse:
    """HTMX partial endpoint: recompute underwriting metrics & live warnings safely."""
    form = await request.form()
    yearly_rows, parse_warnings = _parse_yearly_form(form)
    metrics = calculate_metrics(yearly_rows)
    combined_warnings = list(dict.fromkeys(parse_warnings + metrics["warnings"]))
    metrics["warnings"] = combined_warnings

    return templates.TemplateResponse(
        request=request,
        name="partials/metrics_card.html",
        context={"metrics": metrics},
    )


@app.post("/confirm", response_class=HTMLResponse)
async def confirm(request: Request):
    """Validate confirmed figures, check duplicates, persist to SQLite, and clean temp PDFs."""
    form = await request.form()
    raw_session_id = str(form.get("session_id", "") or "").strip()
    try:
        session_id = validate_session_id(raw_session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid session ID.") from exc

    metadata = read_session_metadata(session_id)
    if not metadata:
        raise HTTPException(status_code=404, detail="Session expired. Please start a new search.")

    try:
        candidate_index = int(str(form.get("candidate_index", "0") or "0"))
    except ValueError:
        candidate_index = 0

    candidates = metadata.get("candidates") or []
    if candidate_index < 0 or candidate_index >= len(candidates):
        raise HTTPException(status_code=400, detail="Invalid candidate index.")

    # Always read source_pdf_url from authoritative session metadata.json.
    authoritative_url = candidates[candidate_index].get("source_pdf_url") or "Manual Upload"

    college_name = str(form.get("college_name", "") or "").strip()
    institute_id = str(form.get("institute_id", "") or "").strip().upper()
    state = str(form.get("state", "") or "").strip()
    category = str(form.get("category", "Engineering") or "Engineering").strip()
    program = canonical_program_header(str(form.get("program", "UG 4Y") or "UG 4Y"))
    nirf_year_raw = str(form.get("nirf_year", "") or "").strip()
    notes = str(form.get("notes", "") or "").strip()
    duplicate_action = str(form.get("duplicate_action", "") or "").strip()

    yearly_rows, parse_warnings = _parse_yearly_form(form)

    try:
        nirf_year = int(nirf_year_raw)
    except ValueError:
        nirf_year = DEFAULT_NIRF_YEAR
        parse_warnings.append(f"Invalid NIRF Year '{nirf_year_raw}'.")

    form_values = {
        "college_name": college_name,
        "institute_id": institute_id,
        "state": state,
        "category": category,
        "program": program,
        "nirf_year": nirf_year,
        "notes": notes,
    }

    if not college_name:
        return _render_confirm(
            request,
            session_id=session_id,
            metadata=metadata,
            candidate_index=candidate_index,
            form_values=form_values,
            yearly_rows=yearly_rows,
            extra_warnings=parse_warnings,
            form_error="College Name is required before saving.",
            status_code=400,
        )

    if category not in CATEGORIES:
        category = "Engineering"
        form_values["category"] = category

    # Filter out completely empty rows and reject duplicate academic years inside the same form.
    non_empty_rows = [
        r
        for r in yearly_rows
        if r["academic_year"]
        or r["intake"] is not None
        or r["graduated"] is not None
        or r["placed"] is not None
        or r["median_salary_inr"] is not None
        or r["higher_studies"] is not None
    ]

    seen_years: set[str] = set()
    dup_year: str | None = None
    for row in non_empty_rows:
        if row["academic_year"]:
            if row["academic_year"] in seen_years:
                dup_year = row["academic_year"]
                break
            seen_years.add(row["academic_year"])
    if dup_year:
        return _render_confirm(
            request,
            session_id=session_id,
            metadata=metadata,
            candidate_index=candidate_index,
            form_values=form_values,
            yearly_rows=yearly_rows,
            extra_warnings=parse_warnings,
            form_error=f"Duplicate academic year '{dup_year}' found in the table. Each row must be unique.",
            status_code=400,
        )

    # Check for existing record in SQLite matching (institute_id, category, program, nirf_year).
    duplicate = find_duplicate(institute_id, category, program, nirf_year)
    if duplicate and duplicate_action not in ("replace", "new"):
        return _render_confirm(
            request,
            session_id=session_id,
            metadata=metadata,
            candidate_index=candidate_index,
            form_values=form_values,
            yearly_rows=yearly_rows,
            extra_warnings=parse_warnings,
            duplicate=duplicate,
            duplicate_prompt=True,
            status_code=409,
        )

    metrics = calculate_metrics(non_empty_rows)
    eval_payload = {
        "institute_id": institute_id or None,
        "college_name": college_name,
        "state": state or None,
        "category": category,
        "program": program,
        "nirf_year": nirf_year,
        "source_pdf_url": authoritative_url,
        "adj_placement_rate": metrics["adj_placement_rate"],
        "completion_rate": metrics["completion_rate"],
        "weighted_median_salary": metrics["weighted_median_salary"],
        "probable_income": metrics["probable_income"],
        "risk_tier": metrics["risk_tier"],
        "notes": notes or None,
    }

    if duplicate and duplicate_action == "replace":
        replace_evaluation(int(duplicate["id"]), eval_payload, non_empty_rows)
    else:
        save_evaluation(eval_payload, non_empty_rows)

    delete_session(session_id)
    return RedirectResponse(url="/records", status_code=303)


@app.post("/cancel/{session_id}")
def cancel(session_id: str) -> RedirectResponse:
    """Discard temporary candidate PDFs and return to the lookup form."""
    try:
        safe_id = validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid session ID.") from exc
    delete_session(safe_id)
    return RedirectResponse(url="/", status_code=303)


@app.get("/records", response_class=HTMLResponse)
def records(
    request: Request,
    q: str = Query(""),
    state: str = Query(""),
    category: str = Query(""),
    year: str = Query(""),
    risk_tier: str = Query(""),
    sort: str = Query("created_desc"),
) -> HTMLResponse:
    """Render saved evaluations dashboard with search, filters, and allowlisted sorting."""
    safe_sort = sort if sort in SORT_ALLOWLIST else "created_desc"
    filters = {
        "q": q,
        "state": state,
        "category": category,
        "year": year,
        "risk_tier": risk_tier,
        "sort": safe_sort,
    }
    rows = list_evaluations(filters=filters)
    options = list_filter_options()

    return templates.TemplateResponse(
        request=request,
        name="records.html",
        context={
            "records": rows,
            "filters": filters,
            "states": options["states"],
            "years": options["years"],
            "categories": CATEGORIES,
            "risk_tiers": RISK_TIERS,
            "sort_labels": SORT_LABELS,
        },
    )


@app.get("/records/export")
def export_records_csv(
    q: str = Query(""),
    state: str = Query(""),
    category: str = Query(""),
    year: str = Query(""),
    risk_tier: str = Query(""),
    sort: str = Query("created_desc"),
) -> StreamingResponse:
    """Stream filtered saved evaluations as a wide-format CSV download."""
    safe_sort = sort if sort in SORT_ALLOWLIST else "created_desc"
    filters = {
        "q": q,
        "state": state,
        "category": category,
        "year": year,
        "risk_tier": risk_tier,
        "sort": safe_sort,
    }
    csv_text = export_csv(filters=filters)
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="nirf_evaluations.csv"'},
    )


@app.get("/records/{record_id}", response_class=HTMLResponse)
def record_detail(request: Request, record_id: int) -> HTMLResponse:
    """Return full evaluation details and 3-year placement breakdown for the modal view."""
    record = get_evaluation(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Record not found.")

    return templates.TemplateResponse(
        request=request,
        name="partials/record_detail.html",
        context={"record": record},
    )


@app.delete("/records/{record_id}", response_class=HTMLResponse)
def remove_record(record_id: int) -> HTMLResponse:
    """Delete a saved evaluation and let HTMX remove the row smoothly."""
    deleted = delete_evaluation(record_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Record not found.")
    return HTMLResponse(content="", status_code=200)
