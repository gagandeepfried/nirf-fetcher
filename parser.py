"""Page-1 candidate scoring and cross-page table extraction for NIRF DCS PDFs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pdfplumber
from rapidfuzz import fuzz

PROGRAM_HEADER_MAP: dict[str, str] = {
    "UG 4Y": "UG [4 Years Program(s)]",
    "UG 5Y": "UG [5 Years Program(s)]",
    "PG 2Y": "PG [2 Years Program(s)]",
    "PG 3Y": "PG [3 Years Program(s)]",
    "Integrated 5Y": "PG-Integrated [5 Years Program(s)]",
}

ALL_KNOWN_PROGRAM_HEADERS: tuple[str, ...] = (
    "UG [4 Years Program(s)]",
    "UG [5 Years Program(s)]",
    "UG [3 Years Program(s)]",
    "UG [6 Years Program(s)]",
    "PG [2 Years Program(s)]",
    "PG [3 Years Program(s)]",
    "PG [1 Year Program(s)]",
    "PG [6 Years Program(s)]",
    "PG-Integrated [5 Years Program(s)]",
)

SECTION_END_MARKERS: tuple[str, ...] = (
    "ph.d student details",
    "financial resources",
    "capital expenditure",
    "operational expenditure",
    "pcs facilities",
    "faculty details",
    "sponsored research",
    "consultancy project",
    "ipr",
    "executive development",
    "accreditation",
)

BOILERPLATE_TOKENS: frozenset[str] = frozenset(
    {
        "college",
        "institute",
        "institution",
        "of",
        "engineering",
        "technology",
        "technological",
        "management",
        "science",
        "sciences",
        "and",
        "the",
        "for",
        "in",
        "indian",
        "national",
        "university",
        "school",
        "studies",
        "research",
    }
)

INSTITUTE_ID_RE = re.compile(r"\b(IR-[A-Z]-[A-Z]-\d+)\b", re.IGNORECASE)
YEAR_RANGE_RE = re.compile(r"\b(20\d{2}\s*-\s*\d{2,4})\b")
NULL_MARKERS: frozenset[str] = frozenset(
    {"", "nil", "na", "n/a", "none", "-", "--", "—", "–", "not applicable", "n.a.", "n.a"}
)


def canonical_program_header(program: str) -> str:
    """Resolve short UI dropdown keys (e.g., 'UG 4Y') to canonical NIRF PDF headers."""
    cleaned = (program or "").strip()
    if cleaned in PROGRAM_HEADER_MAP:
        return PROGRAM_HEADER_MAP[cleaned]
    for key, val in PROGRAM_HEADER_MAP.items():
        if cleaned.lower() == key.lower() or cleaned.lower() == val.lower():
            return val
    return cleaned


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\n", " ")).strip()


def _normalize_name(name: str, strip_boilerplate: bool = False) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower())
    tokens = [tok for tok in cleaned.split() if tok]
    if strip_boilerplate:
        filtered = [tok for tok in tokens if tok not in BOILERPLATE_TOKENS]
        if filtered:
            tokens = filtered
    return " ".join(tokens)


def parse_salary(raw: Any) -> float | None:
    """Parse noisy NIRF salary strings (e.g., '1000000\\n(Ten Lakh)', '₹8,50,000.00') to INR."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw) if raw >= 0 else None

    text = _normalize_text(str(raw))
    if text.lower() in NULL_MARKERS:
        return None

    # Remove parenthetical words such as "(Ten Lakh)" or truncated "(Ten".
    text = re.sub(r"\(.*?\)", " ", text)
    text = re.sub(r"\([^)]*$", " ", text)
    # Strip currency symbols, prefixes, commas, and trailing '/-'.
    text = text.replace("₹", " ").replace(",", "")
    text = re.sub(r"\b(?:rs\.?|inr)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"/-\s*$", "", text.strip())

    if text.strip().lower() in NULL_MARKERS:
        return None

    match = re.search(r"(-?\d+(?:\.\d+)?)", text)
    if not match:
        return None
    value = float(match.group(1))
    return value if value >= 0 else None


def parse_int(raw: Any) -> int | None:
    """Parse an integer cell value, returning None for empty or NIL/NA markers."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, float):
        return int(round(raw)) if raw >= 0 else None

    text = _normalize_text(str(raw))
    if text.lower() in NULL_MARKERS:
        return None
    text = text.replace(",", "")
    match = re.search(r"(-?\d+(?:\.\d+)?)", text)
    if not match:
        return None
    value = int(round(float(match.group(1))))
    return value if value >= 0 else None


def extract_institute_id(text: str) -> str | None:
    """Extract canonical NIRF Institute ID (e.g., IR-E-C-1269) from text."""
    match = INSTITUTE_ID_RE.search(text or "")
    return match.group(1).upper() if match else None


def extract_institute_name(page1_text: str) -> str | None:
    """Isolate the college name from Page 1 DCS header text."""
    if not page1_text:
        return None

    label_match = re.search(
        r"Institute\s+Name\s*[:\-]\s*(.+)",
        page1_text,
        flags=re.IGNORECASE,
    )
    if label_match:
        candidate = label_match.group(1)
        # Trim bracketed Institute ID or trailing markers on the same line.
        candidate = re.split(r"\[|\bIR-[A-Z]-[A-Z]-\d+", candidate, maxsplit=1)[0]
        candidate = _normalize_text(candidate).strip(" -:,")
        if candidate:
            return candidate

    for line in page1_text.splitlines():
        if INSTITUTE_ID_RE.search(line):
            candidate = INSTITUTE_ID_RE.sub("", line)
            candidate = re.sub(r"[\[\]]", " ", candidate)
            candidate = re.sub(r"^\s*Institute\s+Name\s*[:\-]?\s*", "", candidate, flags=re.I)
            candidate = _normalize_text(candidate).strip(" -:,")
            if candidate:
                return candidate
    return None


def score_page1_text(
    page1_text: str,
    college_name: str,
    category: str,
    year: int | str,
) -> dict[str, Any]:
    """Deterministically score Page-1 DCS text on a 0-100 scale with a point breakdown."""
    text = page1_text or ""
    lower = text.lower()
    is_scanned = len(text.strip()) < 50

    dcs_pts = 0.0
    if "data capturing system" in lower or "submitted institute data for nirf" in lower:
        dcs_pts = 30.0

    cat_pts = 0.0
    if category and re.search(rf"\b{re.escape(category.strip())}\b", text, re.IGNORECASE):
        cat_pts = 25.0

    year_pts = 0.0
    year_str = str(year).strip()
    if year_str and re.search(rf"NIRF\s*['’]?\s*{re.escape(year_str)}\b", text, re.IGNORECASE):
        year_pts = 20.0

    extracted_name = extract_institute_name(text)
    if extracted_name:
        q_norm = _normalize_name(college_name, strip_boilerplate=False)
        h_norm = _normalize_name(extracted_name, strip_boilerplate=False)
        ratio = fuzz.token_set_ratio(q_norm, h_norm) if (q_norm and h_norm) else 0.0
    else:
        q_norm = _normalize_name(college_name, strip_boilerplate=True)
        # Inspect header slice only to avoid matching incidental words deep in the page.
        header_slice = text[:800]
        h_norm = _normalize_name(header_slice, strip_boilerplate=True)
        ratio = fuzz.token_set_ratio(q_norm, h_norm) if (q_norm and h_norm) else 0.0

    name_pts = round(ratio * 0.25, 1)
    total = round(dcs_pts + cat_pts + year_pts + name_pts, 1)

    return {
        "score": total,
        "score_breakdown": {
            "dcs_header": dcs_pts,
            "category_match": cat_pts,
            "year_match": year_pts,
            "name_match": name_pts,
        },
        "institute_id": extract_institute_id(text),
        "extracted_name": extracted_name,
        "is_scanned": is_scanned,
    }


def score_candidate(
    pdf_path: Path | str,
    college_name: str,
    category: str,
    year: int | str,
) -> dict[str, Any]:
    """Open a candidate PDF and score Page 1."""
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            if not pdf.pages:
                return {
                    "score": 0.0,
                    "score_breakdown": {
                        "dcs_header": 0.0,
                        "category_match": 0.0,
                        "year_match": 0.0,
                        "name_match": 0.0,
                    },
                    "institute_id": None,
                    "extracted_name": None,
                    "is_scanned": True,
                }
            page1_text = pdf.pages[0].extract_text() or ""
    except Exception as exc:
        return {
            "score": 0.0,
            "score_breakdown": {
                "dcs_header": 0.0,
                "category_match": 0.0,
                "year_match": 0.0,
                "name_match": 0.0,
            },
            "institute_id": None,
            "extracted_name": None,
            "is_scanned": True,
            "error": str(exc),
        }

    return score_page1_text(page1_text, college_name, category, year)


def blank_placement_rows(count: int = 3) -> list[dict[str, Any]]:
    """Return blank editable rows for scanned PDFs or failed table extraction."""
    return [
        {
            "academic_year": "",
            "intake": None,
            "lateral_entry": 0,
            "graduated": None,
            "placed": None,
            "median_salary_inr": None,
            "higher_studies": None,
        }
        for _ in range(count)
    ]


def _header_regex(program_header: str) -> re.Pattern[str]:
    # Allow flexible whitespace around brackets/parens.
    escaped = re.escape(program_header)
    pattern = escaped.replace(r"\ ", r"\s*")
    return re.compile(pattern, re.IGNORECASE)


def _match_program_in_text(text: str) -> str | None:
    """Return the last known NIRF program header mentioned in text."""
    last_pos = -1
    last_hdr: str | None = None
    for hdr in ALL_KNOWN_PROGRAM_HEADERS:
        for match in _header_regex(hdr).finditer(text):
            if match.start() > last_pos:
                last_pos = match.start()
                last_hdr = hdr
    return last_hdr


def _is_placement_table_header(rows: list[list[Any]]) -> int | None:
    """Return the index of the header row inside a table if it looks like Placement & Higher Studies."""
    for idx, row in enumerate(rows[:3]):
        joined = " ".join(_normalize_text(str(cell or "")) for cell in row).lower()
        if "graduating" in joined and "placed" in joined and (
            "median salary" in joined or "higher studies" in joined or "intake" in joined
        ):
            return idx
    return None


def _detect_columns(header_row: list[Any], num_cols: int) -> dict[str, int | None]:
    """Map NIRF Placement & Higher Studies column indices from header text with safe fallbacks."""
    labels = [_normalize_text(str(cell or "")).lower() for cell in header_row]
    mapping: dict[str, int | None] = {
        "academic_year": None,
        "intake": None,
        "lateral_entry": None,
        "graduated": None,
        "placed": None,
        "median_salary_inr": None,
        "higher_studies": None,
    }

    for idx, lbl in enumerate(labels):
        if "admitted in the year" in lbl or ("first year" in lbl and "admitted" in lbl):
            mapping["intake"] = idx
        elif "lateral entry" in lbl:
            mapping["lateral_entry"] = idx
        elif "graduating" in lbl:
            mapping["graduated"] = idx
        elif "students placed" in lbl or (lbl.endswith("placed") and "median" not in lbl):
            mapping["placed"] = idx
        elif "median salary" in lbl:
            mapping["median_salary_inr"] = idx
        elif "higher studies" in lbl:
            mapping["higher_studies"] = idx

    # Fallback: if 'admitted' wasn't found, look for intake column.
    if mapping["intake"] is None:
        for idx, lbl in enumerate(labels):
            if "intake" in lbl:
                mapping["intake"] = idx
                break

    # Pick the 'Academic Year' column closest before 'graduating'.
    if mapping["graduated"] is not None:
        for idx in range(mapping["graduated"] - 1, -1, -1):
            if "academic year" in labels[idx]:
                mapping["academic_year"] = idx
                break

    # Positional fallbacks matching official NIRF DCS templates.
    if mapping["graduated"] is None or mapping["placed"] is None:
        if num_cols >= 10:
            mapping = {
                "academic_year": 5,
                "intake": 2,
                "lateral_entry": 4,
                "graduated": 6,
                "placed": 7,
                "median_salary_inr": 8,
                "higher_studies": 9,
            }
        elif num_cols == 8:
            mapping = {
                "academic_year": 3,
                "intake": 2,
                "lateral_entry": None,
                "graduated": 4,
                "placed": 5,
                "median_salary_inr": 6,
                "higher_studies": 7,
            }
        elif num_cols == 7:
            mapping = {
                "academic_year": 3,
                "intake": 2,
                "lateral_entry": None,
                "graduated": 4,
                "placed": 5,
                "median_salary_inr": 6,
                "higher_studies": None,
            }

    return mapping


def _safe_cell(row: list[Any], idx: int | None) -> Any:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    return row[idx]


def _extract_rows_from_table(
    table: list[list[Any]],
    col_map: dict[str, int | None],
    start_row: int,
) -> list[dict[str, Any]]:
    extracted: list[dict[str, Any]] = []
    for row in table[start_row:]:
        if not row:
            continue
        year_raw = _normalize_text(str(_safe_cell(row, col_map["academic_year"]) or ""))
        if not year_raw:
            # Try scanning for the last academic year pattern before graduated column.
            grad_idx = col_map["graduated"] or len(row)
            for cell in reversed(row[:grad_idx]):
                m = YEAR_RANGE_RE.search(_normalize_text(str(cell or "")))
                if m:
                    year_raw = m.group(1).replace(" ", "")
                    break

        year_match = YEAR_RANGE_RE.search(year_raw)
        if not year_match:
            continue

        academic_year = year_match.group(1).replace(" ", "")
        intake = parse_int(_safe_cell(row, col_map["intake"]))
        lateral = parse_int(_safe_cell(row, col_map["lateral_entry"]))
        graduated = parse_int(_safe_cell(row, col_map["graduated"]))
        placed = parse_int(_safe_cell(row, col_map["placed"]))
        median_salary = parse_salary(_safe_cell(row, col_map["median_salary_inr"]))
        higher_studies = parse_int(_safe_cell(row, col_map["higher_studies"]))

        extracted.append(
            {
                "academic_year": academic_year,
                "intake": intake,
                "lateral_entry": 0 if lateral is None else lateral,
                "graduated": graduated,
                "placed": placed,
                "median_salary_inr": median_salary,
                "higher_studies": higher_studies,
            }
        )
    return extracted


def _build_sanity_warnings(rows: list[dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    for idx, row in enumerate(rows):
        label = row.get("academic_year") or f"Row {idx + 1}"
        intake = row.get("intake")
        lateral = row.get("lateral_entry") or 0
        graduated = row.get("graduated")
        placed = row.get("placed")
        higher = row.get("higher_studies")
        salary = row.get("median_salary_inr")

        missing = []
        if intake is None:
            missing.append("intake")
        if graduated is None:
            missing.append("graduated")
        if placed is None:
            missing.append("placed")
        if salary is None:
            missing.append("median salary")
        if missing:
            warnings.append(f"{label}: missing {', '.join(missing)}.")

        if graduated is not None:
            if intake is not None and graduated > (intake + lateral):
                warnings.append(
                    f"{label}: graduated ({graduated}) exceeds intake + lateral entry ({intake + lateral})."
                )
            if placed is not None and higher is not None and (placed + higher) > graduated:
                warnings.append(
                    f"{label}: placed ({placed}) + higher studies ({higher}) exceeds graduated ({graduated})."
                )
            if higher is not None and max(graduated - higher, 0) == 0 and graduated > 0:
                warnings.append(
                    f"{label}: eligible placement pool is 0 (higher studies equals or exceeds graduated)."
                )
    return warnings


def extract_placement_data_from_pages(
    pages_data: list[dict[str, Any]],
    program: str,
) -> dict[str, Any]:
    """Extract 3-year placement rows for a target program from page-level text/table records.

    Each element of ``pages_data`` should be a dict containing:
      - ``text``: str (full page text, used when tables don't carry explicit ``context_text``)
      - ``tables``: list of either raw ``list[list[str|None]]`` tables or dicts
        ``{"rows": [...], "context_text": "...", "program_header": "..."}``.
    """
    target_header = canonical_program_header(program)
    target_re = _header_regex(target_header)

    in_placement_section = False
    current_program: str | None = None
    last_col_map: dict[str, int | None] | None = None
    collected: list[dict[str, Any]] = []
    seen_years: set[str] = set()

    for page in pages_data:
        page_text = page.get("text") or ""
        page_lower = page_text.lower()

        if "placement & higher studies" in page_lower or "placement and higher studies" in page_lower:
            in_placement_section = True

        tables = page.get("tables") or []
        for tbl_entry in tables:
            if isinstance(tbl_entry, dict):
                rows = tbl_entry.get("rows") or []
                ctx_text = tbl_entry.get("context_text")
                explicit_program = tbl_entry.get("program_header")
            else:
                rows = tbl_entry
                ctx_text = None
                explicit_program = None

            if not rows:
                continue

            # Update section & program context using table-local text when available.
            if ctx_text is not None:
                ctx_lower = ctx_text.lower()
                if "placement & higher studies" in ctx_lower or "placement and higher studies" in ctx_lower:
                    in_placement_section = True
                elif any(marker in ctx_lower for marker in SECTION_END_MARKERS):
                    # Only end section if placement heading didn't reappear later in the same slice.
                    in_placement_section = False
                matched_prog = _match_program_in_text(ctx_text)
                if matched_prog:
                    current_program = matched_prog
            elif explicit_program:
                current_program = canonical_program_header(explicit_program)
                in_placement_section = True
            else:
                matched_prog = _match_program_in_text(page_text)
                if matched_prog:
                    current_program = matched_prog

            header_idx = _is_placement_table_header(rows)
            if header_idx is not None:
                # A table with a Placement header always starts a placement block.
                in_placement_section = True
                num_cols = max(len(r) for r in rows if r)
                col_map = _detect_columns(rows[header_idx], num_cols)
                is_target = current_program is not None and bool(target_re.search(current_program))
                if is_target:
                    last_col_map = col_map
                    data_rows = _extract_rows_from_table(rows, col_map, header_idx + 1)
                    for item in data_rows:
                        if item["academic_year"] not in seen_years:
                            seen_years.add(item["academic_year"])
                            collected.append(item)
                else:
                    last_col_map = None
            elif in_placement_section and last_col_map is not None:
                # Continuation of target program's table after a page break.
                if current_program is not None and target_re.search(current_program):
                    data_rows = _extract_rows_from_table(rows, last_col_map, 0)
                    for item in data_rows:
                        if item["academic_year"] not in seen_years:
                            seen_years.add(item["academic_year"])
                            collected.append(item)

        # If a new major section begins after the tables on this page, turn off section state.
        if any(marker in page_lower for marker in SECTION_END_MARKERS):
            # Only reset if no placement heading appears after the last end marker.
            end_pos = max((page_lower.rfind(m) for m in SECTION_END_MARKERS), default=-1)
            plc_pos = max(
                page_lower.rfind("placement & higher studies"),
                page_lower.rfind("placement and higher studies"),
            )
            if end_pos > plc_pos:
                in_placement_section = False
                last_col_map = None

    if not collected:
        return {
            "program": target_header,
            "rows": blank_placement_rows(3),
            "warnings": [
                f"Could not automatically locate a '{target_header}' placement table. "
                "Please enter the 3-year figures manually while viewing the PDF."
            ],
            "extracted": False,
        }

    # Sort newest-to-oldest and keep up to 3 most recent rows.
    collected.sort(key=lambda r: r["academic_year"], reverse=True)
    rows_top = collected[:3]
    warnings = _build_sanity_warnings(rows_top)
    return {
        "program": target_header,
        "rows": rows_top,
        "warnings": warnings,
        "extracted": True,
    }


def _collect_pdf_pages_with_table_context(pdf_path: Path | str) -> tuple[list[dict[str, Any]], bool]:
    """Use pdfplumber table bboxes to attach preceding page text to each table."""
    pages_data: list[dict[str, Any]] = []
    is_scanned = True

    with pdfplumber.open(str(pdf_path)) as pdf:
        if not pdf.pages:
            return [], True

        page1_text = pdf.pages[0].extract_text() or ""
        is_scanned = len(page1_text.strip()) < 50

        for page in pdf.pages:
            full_text = page.extract_text() or ""
            found_tables = page.find_tables() or []
            # Sort tables top-to-bottom.
            found_tables.sort(key=lambda t: t.bbox[1])

            table_entries: list[dict[str, Any]] = []
            prev_bottom = 0.0
            for tbl in found_tables:
                top_y = max(tbl.bbox[1], prev_bottom)
                try:
                    ctx_crop = page.crop((0, prev_bottom, page.width, max(top_y, prev_bottom + 1)))
                    ctx_text = ctx_crop.extract_text() or ""
                except Exception:
                    ctx_text = ""
                table_entries.append(
                    {
                        "rows": tbl.extract() or [],
                        "context_text": ctx_text,
                    }
                )
                prev_bottom = max(prev_bottom, tbl.bbox[3])

            # Check trailing text after the last table for section end markers.
            trailing_text = ""
            if found_tables and prev_bottom < page.height:
                try:
                    trailing_text = (
                        page.crop((0, prev_bottom, page.width, page.height)).extract_text() or ""
                    )
                except Exception:
                    trailing_text = ""

            pages_data.append(
                {
                    "text": trailing_text if table_entries else full_text,
                    "tables": table_entries,
                }
            )

    return pages_data, is_scanned


def extract_placement_data(pdf_path: Path | str, program: str) -> dict[str, Any]:
    """Extract Placement & Higher Studies rows from a NIRF DCS PDF file."""
    target_header = canonical_program_header(program)
    try:
        pages_data, is_scanned = _collect_pdf_pages_with_table_context(pdf_path)
    except Exception as exc:
        return {
            "program": target_header,
            "rows": blank_placement_rows(3),
            "warnings": [f"Failed to read PDF ({exc}). Please enter figures manually."],
            "extracted": False,
            "is_scanned": True,
        }

    if is_scanned:
        return {
            "program": target_header,
            "rows": blank_placement_rows(3),
            "warnings": [
                "This PDF appears to be scanned or image-only. "
                "Please transcribe the 3-year placement data while viewing the PDF."
            ],
            "extracted": False,
            "is_scanned": True,
        }

    result = extract_placement_data_from_pages(pages_data, target_header)
    result["is_scanned"] = False
    return result
