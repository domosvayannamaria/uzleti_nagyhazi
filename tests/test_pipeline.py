from __future__ import annotations

import json
import shutil
from dataclasses import replace

import pytest

duckdb = pytest.importorskip("duckdb")

from greenestate.cli import run_all  # noqa: E402
from greenestate.config import PROJECT_ROOT, Settings  # noqa: E402
from greenestate.jobs.cache import _records, read_cache  # noqa: E402
from greenestate.jobs.cache import run as cache_run  # noqa: E402


def _temporary_project(tmp_path):
    root = tmp_path / "project"
    (root / "sql").mkdir(parents=True)
    (root / "sql" / "schema.sql").write_text(
        (PROJECT_ROOT / "sql" / "schema.sql").read_text(encoding="utf-8"), encoding="utf-8"
    )
    return Settings.from_env(root)


def _real_data_project(tmp_path):
    settings = _temporary_project(tmp_path)
    shutil.copytree(PROJECT_ROOT / "data" / "input", settings.input_dir)
    return settings


def test_complete_demo_pipeline_builds_exact_star_and_cache(tmp_path):
    settings = _temporary_project(tmp_path)
    run_all(settings, live_openaq=False, demo=True)

    expected_tables = {
        "dim_location",
        "dim_date",
        "dim_property_type",
        "dim_condition",
        "dim_air_quality_category",
        "dim_station",
        "dim_pollutant",
        "fact_real_estate_listing",
        "fact_air_quality",
    }
    with duckdb.connect(str(settings.db_path), read_only=True) as connection:
        tables = {row[0] for row in connection.execute("SHOW TABLES").fetchall()}
        assert expected_tables <= tables
        assert connection.execute("SELECT count(*) FROM dim_location").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM fact_real_estate_listing").fetchone()[0] == 96
        assert connection.execute("SELECT count(*) FROM fact_air_quality").fetchone()[0] == 192
        assert {
            row[0] for row in connection.execute("SELECT district_id FROM dim_location ORDER BY district_id").fetchall()
        } == {19, 20}
        assert connection.execute("SELECT count(*) FROM dim_pollutant WHERE pollutant='pm10'").fetchone()[0] == 1
        assert (
            connection.execute("SELECT count(DISTINCT transaction_type) FROM fact_real_estate_listing").fetchone()[0]
            == 2
        )
        assert connection.execute("SELECT count(DISTINCT room_count) FROM fact_real_estate_listing").fetchone()[0] > 3
        assert (
            connection.execute("SELECT count(*) FROM dim_location WHERE green_space_share_pct IS NOT NULL").fetchone()[
                0
            ]
            == 2
        )
        assert connection.execute("SELECT count(*) FROM dim_air_quality_category").fetchone()[0] == 4
        assert (
            connection.execute(
                "SELECT count(*) FROM fact_real_estate_listing WHERE air_quality_category_key IS NULL"
            ).fetchone()[0]
            == 0
        )
        assert connection.execute("SELECT count(*) FROM vw_property_environment").fetchone()[0] == 96
        assert connection.execute(
            "SELECT transaction_type, count(*) FROM fact_real_estate_listing GROUP BY transaction_type ORDER BY 1"
        ).fetchall() == [("rent", 48), ("sale", 48)]

    cache_payload = json.loads((settings.cache_dir / "district_kpis.json").read_text(encoding="utf-8"))
    assert cache_payload["metadata"]["backend"] == "local_json"
    assert cache_payload["metadata"]["district_count"] == 2
    assert cache_payload["metadata"]["record_count"] == 4
    cached_records, cache_status = read_cache(settings)
    assert cache_status["reader_backend"] == "local_json"
    assert cached_records == _records(settings)
    status = json.loads((settings.data_dir / "pipeline_status.json").read_text(encoding="utf-8"))
    assert all(job["status"] == "completed" for job in status["jobs"].values())


def test_redis_connection_failure_falls_back_to_parity_json(tmp_path):
    settings = _temporary_project(tmp_path)
    run_all(settings, live_openaq=False, demo=True)
    unreachable_redis = replace(settings, redis_url="redis://127.0.0.1:1/0")
    cache_run(unreachable_redis)

    payload = json.loads((settings.cache_dir / "district_kpis.json").read_text(encoding="utf-8"))
    assert payload["metadata"]["backend"] == "local_json"
    assert payload["metadata"]["redis_error"].startswith("ConnectionError:")
    assert payload["districts"] == _records(settings)


def test_real_data_pipeline_loads_listings_air_green_and_insights(tmp_path):
    settings = _real_data_project(tmp_path)
    run_all(settings, live_openaq=False)
    with duckdb.connect(str(settings.db_path), read_only=True) as connection:
        assert connection.execute("SELECT count(*) FROM fact_real_estate_listing").fetchone()[0] == 747
        assert connection.execute(
            "SELECT district_id, transaction_type, count(*) FROM vw_property_environment GROUP BY ALL ORDER BY 1, 2"
        ).fetchall() == [(19, "rent", 72), (19, "sale", 300), (20, "rent", 76), (20, "sale", 299)]
        assert connection.execute("SELECT count(*) FROM fact_air_quality").fetchone()[0] == 30
        assert connection.execute("SELECT DISTINCT aggregation FROM fact_air_quality").fetchall() == [
            ("annual_mean_2024",)
        ]
        assert (
            connection.execute(
                "SELECT count(*) FROM vw_property_environment WHERE green_share_500m_pct IS NULL OR no2 IS NULL"
            ).fetchone()[0]
            == 0
        )
        demo_flag = connection.execute("SELECT bool_or(property_is_demo) FROM vw_property_environment").fetchone()[0]
        assert demo_flag is False
    insights = json.loads((settings.curated_dir / "insights.json").read_text(encoding="utf-8"))
    assert insights["findings"] and insights["hedonic_sale_model"]["n"] > 500
    assert (settings.quality_dir / "excluded_listings.csv").exists()
