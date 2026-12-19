"""Unit tests for deterministic NIRF underwriting calculations."""

import pytest

from calculator import (
    RISK_HIGH,
    RISK_INSUFFICIENT,
    RISK_LOW,
    RISK_MODERATE,
    calculate_metrics,
    determine_risk_tier,
)


def test_three_year_weighted_calculation_with_lateral_entry():
    rows = [
        {
            "academic_year": "2021-22",
            "intake": 100,
            "lateral_entry": 0,
            "graduated": 80,
            "placed": 40,
            "higher_studies": 20,
            "median_salary_inr": 600000,
        },
        {
            "academic_year": "2023-24",
            "intake": 100,
            "lateral_entry": 20,
            "graduated": 108,
            "placed": 72,
            "higher_studies": 18,
            "median_salary_inr": 1000000,
        },
        {
            "academic_year": "2022-23",
            "intake": 100,
            "lateral_entry": 10,
            "graduated": 99,
            "placed": 60,
            "higher_studies": 19,
            "median_salary_inr": 800000,
        },
    ]

    result = calculate_metrics(rows)

    # Sorted newest to oldest: 2023-24, 2022-23, 2021-22
    assert [r["academic_year"] for r in result["yearly"]] == ["2023-24", "2022-23", "2021-22"]

    # Per-year placement rates: 72/90=0.80, 60/80=0.75, 40/60=0.666666...
    expected_placement = 0.50 * 0.80 + 0.30 * 0.75 + 0.20 * (40 / 60)
    # Per-year completion rates: 108/120=0.90, 99/110=0.90, 80/100=0.80
    expected_completion = 0.50 * 0.90 + 0.30 * 0.90 + 0.20 * 0.80
    expected_salary = 0.50 * 1000000 + 0.30 * 800000 + 0.20 * 600000

    assert result["adj_placement_rate"] == pytest.approx(expected_placement)
    assert result["completion_rate"] == pytest.approx(expected_completion)
    assert result["weighted_median_salary"] == pytest.approx(expected_salary)
    assert result["probable_income"] == pytest.approx(expected_placement * expected_salary)
    assert result["risk_tier"] == RISK_LOW
    assert result["warnings"] == []
    assert result["info"] == []


def test_two_year_and_one_year_weight_normalization():
    two_rows = [
        {
            "academic_year": "2023-24",
            "intake": 100,
            "graduated": 90,
            "placed": 60,
            "higher_studies": 10,
            "median_salary_inr": 900000,
        },
        {
            "academic_year": "2022-23",
            "intake": 100,
            "graduated": 80,
            "placed": 40,
            "higher_studies": 0,
            "median_salary_inr": 700000,
        },
    ]
    res2 = calculate_metrics(two_rows)
    # Weights (0.50, 0.30) normalized to (0.625, 0.375)
    assert res2["adj_placement_rate"] == pytest.approx(0.625 * 0.75 + 0.375 * 0.50)
    assert res2["completion_rate"] == pytest.approx(0.625 * 0.90 + 0.375 * 0.80)
    assert res2["weighted_median_salary"] == pytest.approx(0.625 * 900000 + 0.375 * 700000)

    one_row = [two_rows[0]]
    res1 = calculate_metrics(one_row)
    assert res1["adj_placement_rate"] == pytest.approx(0.75)
    assert res1["completion_rate"] == pytest.approx(0.90)
    assert res1["weighted_median_salary"] == pytest.approx(900000)


def test_independent_per_metric_normalization_ignores_missing_or_zero_salary():
    rows = [
        {
            "academic_year": "2023-24",
            "intake": 100,
            "graduated": 90,
            "placed": 70,
            "higher_studies": 10,
            "median_salary_inr": None,  # missing salary
        },
        {
            "academic_year": "2022-23",
            "intake": 100,
            "graduated": 90,
            "placed": 60,
            "higher_studies": 10,
            "median_salary_inr": 800000,
        },
        {
            "academic_year": "2021-22",
            "intake": 100,
            "graduated": 90,
            "placed": 60,
            "higher_studies": 10,
            "median_salary_inr": 0,  # zero salary excluded
        },
    ]
    res = calculate_metrics(rows)
    # Only 2022-23 has valid salary -> weighted median salary must be 800000, not dragged down.
    assert res["weighted_median_salary"] == pytest.approx(800000)
    expected_placement = 0.50 * (70 / 80) + 0.30 * (60 / 80) + 0.20 * (60 / 80)
    assert res["adj_placement_rate"] == pytest.approx(expected_placement)


def test_eligible_pool_zero_returns_none_and_info():
    rows = [
        {
            "academic_year": "2023-24",
            "intake": 50,
            "graduated": 45,
            "placed": 0,
            "higher_studies": 45,
            "median_salary_inr": None,
        }
    ]
    res = calculate_metrics(rows)
    assert res["adj_placement_rate"] is None
    assert res["completion_rate"] == pytest.approx(0.90)
    assert res["probable_income"] is None
    assert res["risk_tier"] == RISK_INSUFFICIENT
    assert any("eligible pool is 0" in msg for msg in res["info"])


def test_rate_capping_and_warnings_when_totals_exceed():
    rows = [
        {
            "academic_year": "2023-24",
            "intake": 100,
            "lateral_entry": 0,
            "graduated": 110,  # exceeds cohort
            "placed": 90,
            "higher_studies": 30,  # placed + higher > graduated
            "median_salary_inr": 1200000,
        }
    ]
    res = calculate_metrics(rows)
    assert res["adj_placement_rate"] == pytest.approx(1.0)
    assert res["completion_rate"] == pytest.approx(1.0)
    assert res["probable_income"] == pytest.approx(1200000)
    assert len(res["warnings"]) == 2
    assert any("capped at 100%" in w and "Placement" in w for w in res["warnings"])
    assert any("capped at 100%" in w and "Completion" in w for w in res["warnings"])


def test_risk_tiers_and_empty_inputs():
    assert determine_risk_tier(0.75, 0.85) == RISK_LOW
    assert determine_risk_tier(0.74, 0.90) == RISK_MODERATE
    assert determine_risk_tier(0.50, 0.70) == RISK_MODERATE
    assert determine_risk_tier(0.49, 0.90) == RISK_HIGH
    assert determine_risk_tier(0.80, 0.65) == RISK_HIGH
    assert determine_risk_tier(None, 0.80) == RISK_INSUFFICIENT

    empty_res = calculate_metrics([])
    assert empty_res["adj_placement_rate"] is None
    assert empty_res["completion_rate"] is None
    assert empty_res["weighted_median_salary"] is None
    assert empty_res["probable_income"] is None
    assert empty_res["risk_tier"] == RISK_INSUFFICIENT
