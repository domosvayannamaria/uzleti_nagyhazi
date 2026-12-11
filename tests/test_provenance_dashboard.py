from __future__ import annotations

import pandas as pd
import pytest

from greenestate.config import Settings
from greenestate.demo import DATES, generate_demo_data
from greenestate.jobs.extract_openaq import run as extract_air_environment
from greenestate.jobs.extract_real_estate import run as extract_real_estate
from greenestate.jobs.transform import run as transform


def test_missing_same_day_pm10_uses_explicit_period_average(tmp_path):
    settings = Settings.from_env(tmp_path)
    generate_demo_data(settings)
    extract_real_estate(settings, demo=True)
    _, measurement_path, _ = extract_air_environment(settings, live=False, demo=True)
    measurements = pd.read_csv(measurement_path)
    first_date = DATES[0]
    keep = ~(measurements["pollutant"].eq("pm10") & measurements["measured_at"].str.startswith(first_date))
    measurements[keep].to_csv(measurement_path, index=False)
    curated = pd.read_csv(transform(settings))
    fallback_rows = curated[curated["listed_date"].eq(first_date)]
    assert fallback_rows["used_period_fallback"].all()
    assert fallback_rows["pm10_value_origin"].eq("station_period_average").all()
    assert fallback_rows["environment_is_demo"].all()
    assert fallback_rows["environment_is_modelled"].all()
    assert fallback_rows["assignment_method"].str.contains("station period average").all()


def test_dashboard_compares_target_districts_without_two_point_correlation():
    for module in ("duckdb", "plotly", "streamlit", "redis"):
        pytest.importorskip(module)
    from greenestate.dashboard import correlation_summary, district_aggregation, district_difference, price_unit

    frame = pd.DataFrame(
        {
            "district_id": [19, 19, 20, 20],
            "district_name": ["XIX. kerület", "XIX. kerület", "XX. kerület", "XX. kerület"],
            "price_per_sqm": [100, 120, 200, 220],
            "pm10": [10, 10, 20, 20],
            "green_space_share_pct": [20, 20, 40, 40],
            "listing_id": ["a", "b", "c", "d"],
            "district_latitude": [47.5] * 4,
            "district_longitude": [19.0] * 4,
            "station_distance_km": [1.0] * 4,
            "used_period_fallback": [False] * 4,
        }
    )
    aggregation = district_aggregation(frame, "pm10")
    pollutant_r, n = correlation_summary(aggregation, "avg_pollutant")
    green_r, green_n = correlation_summary(aggregation, "green_space_share_pct")
    assert len(aggregation) == n == green_n == 2
    assert pollutant_r is None and green_r is None
    assert district_difference(aggregation, "avg_price_per_sqm", "Ft/m²") == (
        "XX. kerület a XIX. kerülethez képest 100.0 Ft/m² értékkel magasabb."
    )
    assert price_unit("sale") == "Ft/m²"
    assert price_unit("rent") == "Ft/m²/hó"
