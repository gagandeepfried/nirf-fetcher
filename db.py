"""SQLite persistence layer for NIRF college evaluations."""

from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent / "nirf_records.db"

SORT_ALLOWLIST: dict[str, str] = {
    "created_desc": "created_at DESC, id DESC",
    "created_asc": "created_at ASC, id ASC",
    "college_asc": "LOWER(college_name) ASC, id DESC",
    "college_desc": "LOWER(college_name) DESC, id DESC",
    "year_desc": "nirf_year DESC, LOWER(college_name) ASC",
    "year_asc": "nirf_year ASC, LOWER(college_name) ASC",
    "placement_desc": "adj_placement_rate IS NULL, adj_placement_rate DESC, id DESC",
    "placement_asc": "adj_placement_rate IS NULL, adj_placement_rate ASC, id DESC",
    "completion_desc": "completion_rate IS NULL, completion_rate DESC, id DESC",
    "completion_asc": "completion_rate IS NULL, completion_rate ASC, id DESC",
    "salary_desc": "weighted_median_salary IS NULL, weighted_median_salary DESC, id DESC",
    "salary_asc": "weighted_median_salary IS NULL, weighted_median_salary ASC, id DESC",
    "probable_desc": "probable_income IS NULL, probable_income DESC, id DESC",
    "probable_asc": "probable_income IS NULL, probable_income ASC, id DESC",
}

YEARLY_CSV_FIELDS = (
    "academic_year",
    "intake",
    "lateral_entry",
    "graduated",
    "placed",
    "median_salary_inr",
    "higher_studies",
)

SUMMARY_CSV_FIELDS = (
    "id",
    "institute_id",
    "college_name",
    "state",
    "category",
    "program",
    "nirf_year",
    "source_pdf_url",
    "adj_placement_rate",
    "completion_rate",
    "weighted_median_salary",
    "probable_income",
    "risk_tier",
    "notes",
    "created_at",
    "updated_at",
)


def get_connection(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    """Open a SQLite connection with foreign-key enforcement enabled."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path | str = DB_PATH) -> None:
    """Create database tables and indexes if they do not exist."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                institute_id TEXT,
                college_name TEXT NOT NULL,
                state TEXT,
                category TEXT NOT NULL,
                program TEXT NOT NULL,
                nirf_year INTEGER NOT NULL,
                source_pdf_url TEXT,
                adj_placement_rate REAL,
                completion_rate REAL,
                weighted_median_salary REAL,
                probable_income REAL,
                risk_tier TEXT,
                notes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS yearly_placements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                evaluation_id INTEGER NOT NULL,
                academic_year TEXT NOT NULL,
                intake INTEGER,
                lateral_entry INTEGER DEFAULT 0,
                graduated INTEGER,
                placed INTEGER,
                median_salary_inr REAL,
                higher_studies INTEGER,
                UNIQUE(evaluation_id, academic_year),
                FOREIGN KEY (evaluation_id) REFERENCES evaluations(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_evaluations_lookup
                ON evaluations(institute_id, category, program, nirf_year);
            """
        )


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _normalize_institute_id(institute_id: Any) -> str | None:
    text = _clean_text(institute_id)
    return text.upper() if text else None


def _insert_yearly_rows(
    conn: sqlite3.Connection,
    evaluation_id: int,
    yearly_rows: list[dict[str, Any]],
) -> None:
    seen_years: set[str] = set()
    for row in yearly_rows:
        academic_year = _clean_text(row.get("academic_year"))
        if not academic_year:
            continue
        if academic_year in seen_years:
            raise ValueError(f"Duplicate academic year in submission: {academic_year}")
        seen_years.add(academic_year)

        lateral_raw = row.get("lateral_entry")
        lateral_val = 0 if lateral_raw is None else int(lateral_raw)

        conn.execute(
            """
            INSERT INTO yearly_placements (
                evaluation_id,
                academic_year,
                intake,
                lateral_entry,
                graduated,
                placed,
                median_salary_inr,
                higher_studies
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evaluation_id,
                academic_year,
                row.get("intake"),
                lateral_val,
                row.get("graduated"),
                row.get("placed"),
                row.get("median_salary_inr"),
                row.get("higher_studies"),
            ),
        )


def find_duplicate(
    institute_id: str | None,
    category: str,
    program: str,
    nirf_year: int,
    db_path: Path | str = DB_PATH,
) -> dict[str, Any] | None:
    """Find an existing evaluation matching canonical institute ID, category, program, and year."""
    norm_id = _normalize_institute_id(institute_id)
    if not norm_id:
        return None

    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT *
            FROM evaluations
            WHERE UPPER(TRIM(COALESCE(institute_id, ''))) = ?
              AND LOWER(TRIM(category)) = LOWER(TRIM(?))
              AND LOWER(TRIM(program)) = LOWER(TRIM(?))
              AND nirf_year = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (norm_id, category, program, int(nirf_year)),
        ).fetchone()
    return dict(row) if row else None


def save_evaluation(
    data: dict[str, Any],
    yearly_rows: list[dict[str, Any]],
    db_path: Path | str = DB_PATH,
) -> int:
    """Insert a new evaluation and its yearly placement rows in a single transaction."""
    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO evaluations (
                institute_id,
                college_name,
                state,
                category,
                program,
                nirf_year,
                source_pdf_url,
                adj_placement_rate,
                completion_rate,
                weighted_median_salary,
                probable_income,
                risk_tier,
                notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _normalize_institute_id(data.get("institute_id")),
                str(data["college_name"]).strip(),
                _clean_text(data.get("state")),
                str(data["category"]).strip(),
                str(data["program"]).strip(),
                int(data["nirf_year"]),
                _clean_text(data.get("source_pdf_url")),
                data.get("adj_placement_rate"),
                data.get("completion_rate"),
                data.get("weighted_median_salary"),
                data.get("probable_income"),
                _clean_text(data.get("risk_tier")),
                _clean_text(data.get("notes")),
            ),
        )
        evaluation_id = int(cursor.lastrowid)
        _insert_yearly_rows(conn, evaluation_id, yearly_rows)
        conn.commit()
        return evaluation_id


def replace_evaluation(
    evaluation_id: int,
    data: dict[str, Any],
    yearly_rows: list[dict[str, Any]],
    db_path: Path | str = DB_PATH,
) -> bool:
    """Update an existing evaluation and replace its yearly rows atomically."""
    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            UPDATE evaluations
            SET institute_id = ?,
                college_name = ?,
                state = ?,
                category = ?,
                program = ?,
                nirf_year = ?,
                source_pdf_url = ?,
                adj_placement_rate = ?,
                completion_rate = ?,
                weighted_median_salary = ?,
                probable_income = ?,
                risk_tier = ?,
                notes = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                _normalize_institute_id(data.get("institute_id")),
                str(data["college_name"]).strip(),
                _clean_text(data.get("state")),
                str(data["category"]).strip(),
                str(data["program"]).strip(),
                int(data["nirf_year"]),
                _clean_text(data.get("source_pdf_url")),
                data.get("adj_placement_rate"),
                data.get("completion_rate"),
                data.get("weighted_median_salary"),
                data.get("probable_income"),
                _clean_text(data.get("risk_tier")),
                _clean_text(data.get("notes")),
                int(evaluation_id),
            ),
        )
        if cursor.rowcount == 0:
            return False

        conn.execute("DELETE FROM yearly_placements WHERE evaluation_id = ?", (int(evaluation_id),))
        _insert_yearly_rows(conn, int(evaluation_id), yearly_rows)
        conn.commit()
        return True


def _fetch_yearly_for_ids(
    conn: sqlite3.Connection,
    evaluation_ids: list[int],
) -> dict[int, list[dict[str, Any]]]:
    if not evaluation_ids:
        return {}
    placeholders = ",".join("?" for _ in evaluation_ids)
    rows = conn.execute(
        f"""
        SELECT *
        FROM yearly_placements
        WHERE evaluation_id IN ({placeholders})
        ORDER BY academic_year DESC, id ASC
        """,
        evaluation_ids,
    ).fetchall()
    grouped: dict[int, list[dict[str, Any]]] = {eid: [] for eid in evaluation_ids}
    for row in rows:
        grouped[int(row["evaluation_id"])].append(dict(row))
    return grouped


def get_evaluation(record_id: int, db_path: Path | str = DB_PATH) -> dict[str, Any] | None:
    """Return a single evaluation with its yearly placement rows sorted newest to oldest."""
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM evaluations WHERE id = ?", (int(record_id),)).fetchone()
        if not row:
            return None
        record = dict(row)
        record["yearly_placements"] = _fetch_yearly_for_ids(conn, [int(record_id)]).get(
            int(record_id), []
        )
        return record


def list_evaluations(
    filters: dict[str, Any] | None = None,
    db_path: Path | str = DB_PATH,
    include_yearly: bool = False,
) -> list[dict[str, Any]]:
    """List saved evaluations with optional search, filters, and allowlisted sorting."""
    filters = filters or {}
    clauses: list[str] = []
    params: list[Any] = []

    q = _clean_text(filters.get("q"))
    if q:
        pattern = f"%{q}%"
        clauses.append(
            "(college_name LIKE ? OR COALESCE(institute_id, '') LIKE ? OR COALESCE(state, '') LIKE ?)"
        )
        params.extend([pattern, pattern, pattern])

    state = _clean_text(filters.get("state"))
    if state:
        clauses.append("LOWER(COALESCE(state, '')) = LOWER(?)")
        params.append(state)

    category = _clean_text(filters.get("category"))
    if category:
        clauses.append("LOWER(category) = LOWER(?)")
        params.append(category)

    year_raw = filters.get("year")
    if year_raw not in (None, ""):
        try:
            year_val = int(year_raw)
        except (TypeError, ValueError):
            year_val = None
        if year_val is not None:
            clauses.append("nirf_year = ?")
            params.append(year_val)

    risk_tier = _clean_text(filters.get("risk_tier"))
    if risk_tier:
        clauses.append("LOWER(COALESCE(risk_tier, '')) = LOWER(?)")
        params.append(risk_tier)

    sort_key = _clean_text(filters.get("sort")) or "created_desc"
    order_sql = SORT_ALLOWLIST.get(sort_key, SORT_ALLOWLIST["created_desc"])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM evaluations {where_sql} ORDER BY {order_sql}"

    with get_connection(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        records = [dict(row) for row in rows]
        if include_yearly and records:
            ids = [int(r["id"]) for r in records]
            yearly_map = _fetch_yearly_for_ids(conn, ids)
            for rec in records:
                rec["yearly_placements"] = yearly_map.get(int(rec["id"]), [])
        return records


def list_filter_options(db_path: Path | str = DB_PATH) -> dict[str, list[Any]]:
    """Return distinct states and years present in saved evaluations for dropdown filters."""
    with get_connection(db_path) as conn:
        states = [
            row["state"]
            for row in conn.execute(
                """
                SELECT DISTINCT state
                FROM evaluations
                WHERE state IS NOT NULL AND TRIM(state) != ''
                ORDER BY LOWER(state) ASC
                """
            ).fetchall()
        ]
        years = [
            row["nirf_year"]
            for row in conn.execute(
                "SELECT DISTINCT nirf_year FROM evaluations ORDER BY nirf_year DESC"
            ).fetchall()
        ]
    return {"states": states, "years": years}


def delete_evaluation(record_id: int, db_path: Path | str = DB_PATH) -> bool:
    """Delete an evaluation and cascade-delete its yearly placement rows."""
    with get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM evaluations WHERE id = ?", (int(record_id),))
        conn.commit()
        return cursor.rowcount > 0


def _sanitize_csv_cell(value: Any) -> Any:
    """Guard string cells against spreadsheet formula injection."""
    if value is None:
        return ""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


def export_csv(
    filters: dict[str, Any] | None = None,
    db_path: Path | str = DB_PATH,
) -> str:
    """Export filtered evaluations as wide-format CSV (1 row per evaluation + y1..y3 columns)."""
    records = list_evaluations(filters=filters, db_path=db_path, include_yearly=True)

    headers = list(SUMMARY_CSV_FIELDS)
    for idx in (1, 2, 3):
        for field in YEARLY_CSV_FIELDS:
            headers.append(f"y{idx}_{field}")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)

    for rec in records:
        row: list[Any] = [_sanitize_csv_cell(rec.get(field)) for field in SUMMARY_CSV_FIELDS]
        yearly = rec.get("yearly_placements", [])[:3]
        for idx in range(3):
            if idx < len(yearly):
                y = yearly[idx]
                row.extend(_sanitize_csv_cell(y.get(field)) for field in YEARLY_CSV_FIELDS)
            else:
                row.extend([""] * len(YEARLY_CSV_FIELDS))
        writer.writerow(row)

    return buf.getvalue()
