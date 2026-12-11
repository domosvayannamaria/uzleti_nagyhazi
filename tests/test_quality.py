from __future__ import annotations

import pandas as pd

from greenestate.quality import validate_environment, validate_green_space, validate_properties


def _property(**overrides):
    row = {
        "listing_id": "A",
        "district_id": 19,
        "district_name": "XIX. kerület",
        "listed_date": "2024-01-01",
        "transaction_type": "sale",
        "property_type": "lakás",
        "condition": "jó",
        "room_count": 2,
        "area_sqm": 50,
        "price_huf": 50_000_000,
        "price_per_sqm": 1_000_000,
        "latitude": 47.5,
        "longitude": 19.05,
    }
    row.update(overrides)
    return row


def test_property_quality_is_purpose_aware_and_checks_rooms():
    frame = pd.DataFrame(
        [
            _property(),
            _property(listing_id="B", transaction_type="rent", price_huf=250_000, price_per_sqm=5_000),
            _property(listing_id="C", transaction_type="rent", price_huf=50_000_000, price_per_sqm=1_000_000),
            _property(listing_id="D", room_count=0, district_id=18, district_name="XVIII. kerület"),
        ]
    )
    checks = {check.name: check for check in validate_properties(frame)}
    assert checks["property_price_per_sqm_purpose_plausible"].failed_rows == 1
    assert checks["property_room_count_plausible"].failed_rows == 1
    assert checks["property_district"].failed_rows == 1


def test_property_quality_rejects_out_of_scope_and_mismatched_district_name():
    frame = pd.DataFrame(
        [
            _property(listing_id="outside", district_id=21, district_name="XXI. kerület"),
            _property(listing_id="mismatch", district_id=19, district_name="XX. kerület"),
        ]
    )
    checks = {check.name: check for check in validate_properties(frame)}
    assert checks["property_district"].failed_rows == 1
    assert checks["property_district_name"].failed_rows == 2


def test_environment_quality_accepts_pm10_and_rejects_unknown_pollutant():
    frame = pd.DataFrame(
        [
            {"station_id": "S1", "measured_at": "2024-01-01", "pollutant": "pm10", "value": 12, "unit": "µg/m³"},
            {"station_id": "S2", "measured_at": "2024-01-01", "pollutant": "co2", "value": -1, "unit": "µg/m³"},
        ]
    )
    checks = {check.name: check for check in validate_environment(frame)}
    assert checks["environment_supported_pollutants"].failed_rows == 1
    assert checks["environment_values_plausible"].failed_rows == 1


def test_green_quality_requires_one_valid_row_for_each_target_district():
    frame = pd.DataFrame(
        {
            "district_id": [19, 20],
            "district_name": ["XIX. kerület", "XX. kerület"],
            "green_space_share_pct": [23, 31],
            "source_name": "custom",
            "is_demo": False,
            "is_modelled": False,
        }
    )
    assert all(check.passed for check in validate_green_space(frame))
    frame.loc[0, "green_space_share_pct"] = 101
    checks = {check.name: check for check in validate_green_space(frame)}
    assert checks["green_share_range"].failed_rows == 1


def test_green_quality_rejects_other_or_mismatched_districts():
    frame = pd.DataFrame(
        {
            "district_id": [19, 21],
            "district_name": ["XX. kerület", "XXI. kerület"],
            "green_space_share_pct": [23, 31],
            "source_name": "custom",
            "is_demo": False,
            "is_modelled": False,
        }
    )
    checks = {check.name: check for check in validate_green_space(frame)}
    assert checks["green_district"].failed_rows == 1
    assert checks["green_district_name"].failed_rows == 2
    assert not checks["green_all_districts"].passed
