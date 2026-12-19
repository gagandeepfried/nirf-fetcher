"""Offline unit tests for NIRF salary parsing, Page-1 scoring, and table extraction."""

import json
from pathlib import Path

import pytest

from parser import (
    canonical_program_header,
    extract_institute_id,
    extract_institute_name,
    extract_placement_data_from_pages,
    parse_salary,
    score_page1_text,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "sample_dcs.json"


@pytest.fixture
def dcs_fixtures():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1000000(Ten Lakh)", 1000000.0),
        ("1000000\n(Ten Lakh)", 1000000.0),
        ("8,50,000", 850000.0),
        ("₹8,50,000.00", 850000.0),
        ("Rs. 12,30,500/-", 1230500.0),
        ("INR 6,00,000 (Six Lakh)", 600000.0),
        ("NIL", None),
        ("N/A", None),
        ("NA", None),
        ("-", None),
        ("", None),
        (None, None),
        (950000, 950000.0),
    ],
)
def test_parse_salary(raw, expected):
    assert parse_salary(raw) == expected


def test_program_header_mapping():
    assert canonical_program_header("UG 4Y") == "UG [4 Years Program(s)]"
    assert canonical_program_header("PG 2Y") == "PG [2 Years Program(s)]"
    assert canonical_program_header("Integrated 5Y") == "PG-Integrated [5 Years Program(s)]"
    assert canonical_program_header("UG [5 Years Program(s)]") == "UG [5 Years Program(s)]"


def test_page1_scoring_and_header_isolation(dcs_fixtures):
    match = score_page1_text(
        dcs_fixtures["engineering_page1"],
        college_name="Indian Institute of Technology Madras",
        category="Engineering",
        year=2025,
    )
    assert match["institute_id"] == "IR-E-U-0456"
    assert match["extracted_name"] == "Indian Institute of Technology Madras"
    assert match["is_scanned"] is False
    assert match["score"] == pytest.approx(100.0)

    # Wrong year must not earn the +20 NIRF year bonus.
    wrong_year = score_page1_text(
        dcs_fixtures["engineering_page1"],
        college_name="Indian Institute of Technology Madras",
        category="Engineering",
        year=2026,
    )
    assert wrong_year["score_breakdown"]["year_match"] == 0.0
    assert wrong_year["score"] == pytest.approx(80.0)

    # Header isolation prevents boilerplate college names from tying with exact matches.
    generic = score_page1_text(
        dcs_fixtures["generic_other_college_page1"],
        college_name="Indian Institute of Technology Madras",
        category="Engineering",
        year=2025,
    )
    assert generic["score"] < match["score"]
    assert extract_institute_id(dcs_fixtures["generic_other_college_page1"]) == "IR-E-C-9999"
    assert extract_institute_name("Short text") is None


def test_scanned_page_detection():
    res = score_page1_text("  ", "Any College", "Engineering", 2025)
    assert res["is_scanned"] is True


def test_cross_page_engineering_extraction(dcs_fixtures):
    result = extract_placement_data_from_pages(
        dcs_fixtures["engineering_cross_page"],
        program="UG 4Y",
    )
    assert result["extracted"] is True
    assert result["program"] == "UG [4 Years Program(s)]"
    assert len(result["rows"]) == 3

    latest, mid, oldest = result["rows"]
    assert latest["academic_year"] == "2023-24"
    assert latest["intake"] == 118  # first-year admitted, NOT sanctioned 120
    assert latest["lateral_entry"] == 12
    assert latest["graduated"] == 120
    assert latest["placed"] == 90
    assert latest["median_salary_inr"] == pytest.approx(1000000.0)
    assert latest["higher_studies"] == 20

    assert mid["median_salary_inr"] == pytest.approx(850000.0)
    assert oldest["academic_year"] == "2021-22"
    assert oldest["lateral_entry"] == 8
    assert oldest["median_salary_inr"] == pytest.approx(725000.0)
    assert result["warnings"] == []


def test_multi_program_same_page_extracts_target_only(dcs_fixtures):
    pg_res = extract_placement_data_from_pages(
        dcs_fixtures["multi_program_same_page"],
        program="PG 2Y",
    )
    assert pg_res["extracted"] is True
    assert len(pg_res["rows"]) == 3
    assert pg_res["rows"][0]["intake"] == 58
    assert pg_res["rows"][0]["lateral_entry"] == 0
    assert pg_res["rows"][0]["placed"] == 48
    assert pg_res["rows"][0]["median_salary_inr"] == pytest.approx(1450000.0)
    assert pg_res["rows"][1]["median_salary_inr"] is None  # NIL mapped to None
    assert any("missing median salary" in w for w in pg_res["warnings"])

    ug_res = extract_placement_data_from_pages(
        dcs_fixtures["multi_program_same_page"],
        program="UG 4Y",
    )
    assert ug_res["extracted"] is True
    assert len(ug_res["rows"]) == 1
    assert ug_res["rows"][0]["placed"] == 75
    assert ug_res["rows"][0]["median_salary_inr"] == pytest.approx(900000.0)


def test_missing_program_returns_blank_rows(dcs_fixtures):
    res = extract_placement_data_from_pages(
        dcs_fixtures["engineering_cross_page"],
        program="PG 2Y",
    )
    assert res["extracted"] is False
    assert len(res["rows"]) == 3
    assert all(r["academic_year"] == "" for r in res["rows"])
    assert res["warnings"]
