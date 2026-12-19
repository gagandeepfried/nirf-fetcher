"""Deterministic underwriting and probable-income calculations for NIRF placement data."""

from __future__ import annotations

import re
from typing import Any

# Base weights for [latest, year-1, year-2] sorted newest to oldest.
YEAR_WEIGHTS: tuple[float, ...] = (0.50, 0.30, 0.20)

# Placement & completion risk-tier thresholds (edit these constants to tune risk policy).
# Note: Risk tier evaluates placement & completion rates only, not salary level.
LOW_RISK_MIN_PLACEMENT_RATE: float = 0.75
LOW_RISK_MIN_COMPLETION_RATE: float = 0.85
MODERATE_RISK_MIN_PLACEMENT_RATE: float = 0.50
MODERATE_RISK_MIN_COMPLETION_RATE: float = 0.70

RISK_LOW = "Low Risk"
RISK_MODERATE = "Moderate Risk"
RISK_HIGH = "High Risk"
RISK_INSUFFICIENT = "Insufficient Data"

# Switch to "sanctioned" only if you also store sanctioned_intake and update cohort logic below.
COHORT_MODE = "admitted_plus_lateral"


def _to_optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    return int(round(float(text)))


def _to_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    return float(text)


def _year_sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, str, int]:
    idx, row = item
    year_str = str(row.get("academic_year") or "").strip()
    if not year_str:
        return (1, 0, "", idx)
    match = re.search(r"(\d{4})", year_str)
    if match:
        return (0, -int(match.group(1)), year_str, idx)
    return (0, 0, year_str, idx)


def sort_rows_newest_first(yearly_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return yearly rows sorted newest-to-oldest by academic year."""
    return [row for _, row in sorted(enumerate(yearly_rows), key=_year_sort_key)]


def _weighted_average(
    values: list[float | None],
    weights: tuple[float, ...] = YEAR_WEIGHTS,
) -> float | None:
    """Compute a weighted average over non-None entries, re-normalizing weights to sum to 1.0."""
    valid = [
        (val, w)
        for val, w in zip(values, weights)
        if val is not None and w > 0
    ]
    if not valid:
        return None
    total_weight = sum(w for _, w in valid)
    if total_weight <= 0:
        return None
    return sum(val * w for val, w in valid) / total_weight


def determine_risk_tier(
    adj_placement_rate: float | None,
    completion_rate: float | None,
) -> str:
    """Classify placement/completion risk using top-level configurable thresholds."""
    if adj_placement_rate is None or completion_rate is None:
        return RISK_INSUFFICIENT
    if (
        adj_placement_rate >= LOW_RISK_MIN_PLACEMENT_RATE
        and completion_rate >= LOW_RISK_MIN_COMPLETION_RATE
    ):
        return RISK_LOW
    if (
        adj_placement_rate >= MODERATE_RISK_MIN_PLACEMENT_RATE
        and completion_rate >= MODERATE_RISK_MIN_COMPLETION_RATE
    ):
        return RISK_MODERATE
    return RISK_HIGH


def calculate_metrics(yearly_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate per-year and 3-year weighted underwriting metrics plus non-blocking warnings."""
    ordered = sort_rows_newest_first(yearly_rows)
    warnings: list[str] = []
    info: list[str] = []
    yearly_results: list[dict[str, Any]] = []

    for idx, row in enumerate(ordered):
        year_str = str(row.get("academic_year") or "").strip()
        label = year_str or f"Row {idx + 1}"

        intake = _to_optional_int(row.get("intake"))
        lateral_entry = _to_optional_int(row.get("lateral_entry"))
        graduated = _to_optional_int(row.get("graduated"))
        placed = _to_optional_int(row.get("placed"))
        higher_studies = _to_optional_int(row.get("higher_studies"))
        median_salary = _to_optional_float(row.get("median_salary_inr"))

        # Guard against negative values while flagging them clearly.
        for field_name, val in (
            ("intake", intake),
            ("lateral_entry", lateral_entry),
            ("graduated", graduated),
            ("placed", placed),
            ("higher_studies", higher_studies),
            ("median_salary_inr", median_salary),
        ):
            if val is not None and val < 0:
                warnings.append(f"{label}: {field_name} cannot be negative ({val}).")

        intake_safe = max(intake, 0) if intake is not None else None
        lateral_safe = max(lateral_entry, 0) if lateral_entry is not None else 0
        graduated_safe = max(graduated, 0) if graduated is not None else None
        placed_safe = max(placed, 0) if placed is not None else None
        higher_safe = max(higher_studies, 0) if higher_studies is not None else 0
        salary_safe = median_salary if (median_salary is not None and median_salary >= 0) else None

        # Cohort denominator: first-year admitted + lateral entry (UG Engineering).
        cohort: int | None
        if intake_safe is None and lateral_entry is None:
            cohort = None
        else:
            cohort = (intake_safe or 0) + lateral_safe

        # Eligible pool for placement = graduated - higher_studies.
        eligible_pool: int | None = None
        year_adj_placement_rate: float | None = None
        if graduated_safe is not None:
            eligible_pool = max(graduated_safe - higher_safe, 0)
            if placed_safe is not None and (placed_safe + higher_safe) > graduated_safe:
                warnings.append(
                    f"{label}: placed ({placed_safe}) + higher studies ({higher_safe}) "
                    f"exceeds graduated ({graduated_safe}). Placement rate capped at 100%."
                )
            if placed_safe is not None:
                if eligible_pool > 0:
                    raw_placement = placed_safe / eligible_pool
                    year_adj_placement_rate = min(raw_placement, 1.0)
                else:
                    if graduated_safe > 0:
                        info.append(
                            f"{label}: eligible pool is 0 (all graduates opted for higher studies "
                            "or data missing); placement rate excluded from weighting."
                        )
                    year_adj_placement_rate = None

        year_completion_rate: float | None = None
        if graduated_safe is not None and cohort is not None and cohort > 0:
            raw_completion = graduated_safe / cohort
            if graduated_safe > cohort:
                warnings.append(
                    f"{label}: graduated ({graduated_safe}) exceeds cohort "
                    f"(intake + lateral entry = {cohort}). Completion rate capped at 100%."
                )
            year_completion_rate = min(raw_completion, 1.0)

        yearly_results.append(
            {
                "academic_year": year_str,
                "intake": intake_safe,
                "lateral_entry": lateral_safe,
                "cohort": cohort,
                "graduated": graduated_safe,
                "placed": placed_safe,
                "higher_studies": higher_studies if higher_studies is None else higher_safe,
                "eligible_pool": eligible_pool,
                "median_salary_inr": salary_safe,
                "year_adj_placement_rate": year_adj_placement_rate,
                "year_completion_rate": year_completion_rate,
            }
        )

    # Independent per-metric weight normalization across the 3 newest years.
    adj_placement_rate = _weighted_average(
        [r["year_adj_placement_rate"] for r in yearly_results]
    )
    completion_rate = _weighted_average(
        [r["year_completion_rate"] for r in yearly_results]
    )
    valid_salaries = [
        r["median_salary_inr"]
        if (r["median_salary_inr"] is not None and r["median_salary_inr"] > 0)
        else None
        for r in yearly_results
    ]
    weighted_median_salary = _weighted_average(valid_salaries)

    probable_income: float | None = None
    if adj_placement_rate is not None and weighted_median_salary is not None:
        probable_income = adj_placement_rate * weighted_median_salary

    risk_tier = determine_risk_tier(adj_placement_rate, completion_rate)

    return {
        "yearly": yearly_results,
        "adj_placement_rate": adj_placement_rate,
        "completion_rate": completion_rate,
        "weighted_median_salary": weighted_median_salary,
        "probable_income": probable_income,
        "risk_tier": risk_tier,
        "warnings": warnings,
        "info": info,
    }
