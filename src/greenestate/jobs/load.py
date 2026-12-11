"""4. job: a curated adatok betöltése a DuckDB csillagsémába."""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import pandas as pd

from greenestate.config import Settings
from greenestate.utils import utc_now_iso, write_json

TABLES = (
    "fact_air_quality",
    "fact_real_estate_listing",
    "dim_pollutant",
    "dim_station",
    "dim_air_quality_category",
    "dim_condition",
    "dim_property_type",
    "dim_date",
    "dim_location",
)
LEGACY_TABLES = ("fact_property", "dim_district")
EXTENDED_LISTING_COLUMNS = (
    "room_category",
    "is_new_build",
    "floor_number",
    "street",
    "url",
    "geocode_level",
    "location_is_approximate",
    "pm25_station_id",
    "pm10_station_id",
    "no2_station_id",
    "pm25_station_distance_km",
    "pm10_station_distance_km",
    "no2_station_distance_km",
    "pm25_idw",
    "pm10_idw",
    "no2_idw",
    "green_share_300m_pct",
    "green_share_500m_pct",
    "nearest_park_forest_m",
)


def _dimension(values: list[object], value_column: str, key_column: str) -> pd.DataFrame:
    unique = sorted(set(values), key=str)
    return pd.DataFrame({key_column: range(1, len(unique) + 1), value_column: unique})


def run(settings: Settings) -> Path:
    settings.ensure_directories()
    curated_path = settings.curated_dir / "property_environment.csv"
    measurements_path = settings.staging_dir / "measurements.csv"
    stations_path = settings.staging_dir / "stations.csv"
    if not curated_path.exists() or not measurements_path.exists() or not stations_path.exists():
        raise FileNotFoundError("Hiányzik a curated vagy valamelyik staging állomány.")
    frame = pd.read_csv(curated_path, dtype={"station_id": str})
    measurements = pd.read_csv(measurements_path, dtype={"station_id": str})
    source_stations = pd.read_csv(stations_path, dtype={"station_id": str})
    frame["listed_date"] = pd.to_datetime(frame["listed_date"]).dt.date
    measurements["full_date"] = pd.to_datetime(measurements["measured_at"], utc=True).dt.date

    location = (
        frame.groupby(["district_id", "district_name"], as_index=False)
        .agg(
            latitude=("latitude", "mean"),
            longitude=("longitude", "mean"),
            green_space_share_pct=("green_space_share_pct", "first"),
            green_source_name=("green_source_name", "first"),
            green_is_demo=("green_is_demo", "max"),
            green_is_modelled=("green_is_modelled", "max"),
        )
        .sort_values("district_id")
        .reset_index(drop=True)
    )
    location.insert(0, "location_key", range(1, len(location) + 1))
    date_values = sorted(set(frame["listed_date"]).union(measurements["full_date"]))
    date_dim = pd.DataFrame({"full_date": date_values})
    date_dim.insert(0, "date_key", range(1, len(date_dim) + 1))
    date_series = pd.to_datetime(date_dim["full_date"])
    date_dim["year"] = date_series.dt.year
    date_dim["quarter"] = date_series.dt.quarter
    date_dim["month"] = date_series.dt.month
    date_dim["month_name"] = date_series.dt.month_name()
    property_type = _dimension(frame["property_type"].tolist(), "property_type", "property_type_key")
    condition = _dimension(frame["condition"].tolist(), "condition", "condition_key")
    category = pd.DataFrame(
        {
            "air_quality_category_key": [1, 2, 3, 4],
            "category_code": ["low", "moderate", "high", "very_high"],
            "category_label_hu": ["alacsony", "mérsékelt", "magas", "nagyon magas"],
            "severity_order": [1, 2, 3, 4],
            "mapping_note": [
                "Oktatási kategória: PM2.5 ≤10, PM10 ≤20, NO2 ≤40, O3 ≤60 µg/m³; legrosszabb sáv.",
                "Oktatási kategória: első küszöb felett, legfeljebb 20/40/90/100 µg/m³.",
                "Oktatási kategória: második küszöb felett, legfeljebb 35/70/120/140 µg/m³.",
                "Oktatási kategória: a harmadik küszöb felett; nem hivatalos EEA AQI.",
            ],
        }
    )
    station_columns = ["station_id", "station_name", "latitude", "longitude", "provider"]
    station = (
        source_stations[station_columns].drop_duplicates("station_id").sort_values("station_id").reset_index(drop=True)
    )
    station.insert(0, "station_key", range(1, len(station) + 1))
    pollutants = sorted(set(measurements["pollutant"]))
    units = measurements.groupby("pollutant")["canonical_unit"].first().to_dict()
    pollutant = pd.DataFrame(
        {
            "pollutant_key": range(1, len(pollutants) + 1),
            "pollutant": pollutants,
            "canonical_unit": [units[item] for item in pollutants],
        }
    )

    fact = frame.merge(location[["location_key", "district_id"]], on="district_id")
    fact = fact.merge(date_dim[["date_key", "full_date"]], left_on="listed_date", right_on="full_date")
    fact = fact.merge(property_type, on="property_type")
    fact = fact.merge(condition, on="condition")
    fact = fact.merge(station[["station_key", "station_id"]], on="station_id")
    fact = fact.merge(
        category[["air_quality_category_key", "category_code"]],
        left_on="air_quality_category",
        right_on="category_code",
    )
    if len(fact) != len(frame):
        raise ValueError("A dimenziófeloldás során ingatlanrekord veszett el.")
    fact = fact.sort_values("listing_id").reset_index(drop=True)
    fact.insert(0, "listing_key", range(1, len(fact) + 1))
    fact["loaded_at"] = pd.Timestamp.now(tz="UTC").tz_localize(None)
    fact_columns = [
        "listing_key",
        "listing_id",
        "location_key",
        "date_key",
        "property_type_key",
        "condition_key",
        "station_key",
        "air_quality_category_key",
        "transaction_type",
        "room_count",
        "area_sqm",
        "price_huf",
        "price_per_sqm",
        "latitude",
        "longitude",
        "station_distance_km",
        "pm25",
        "pm10",
        "no2",
        "o3",
        "pm25_value_origin",
        "pm10_value_origin",
        "no2_value_origin",
        "o3_value_origin",
        "used_period_fallback",
        "assignment_method",
        "green_space_share_pct",
        "source_name",
        "environment_source_name",
        "green_source_name",
        "property_is_demo",
        "property_is_modelled",
        "environment_is_demo",
        "environment_is_modelled",
        "green_is_demo",
        "green_is_modelled",
        *EXTENDED_LISTING_COLUMNS,
        "loaded_at",
    ]
    fact = fact.reindex(columns=fact_columns)
    for column in ("is_new_build", "location_is_approximate"):
        fact[column] = fact[column].map(lambda value: None if pd.isna(value) else str(value).lower() == "true")

    air = measurements.merge(station[["station_key", "station_id"]], on="station_id")
    air = air.merge(date_dim[["date_key", "full_date"]], on="full_date")
    air = air.merge(pollutant[["pollutant_key", "pollutant"]], on="pollutant")
    air["value_origin"] = "station_observation"
    if "aggregation" not in air:
        air["aggregation"] = "observation"
    air["aggregation"] = air["aggregation"].fillna("observation")
    if "data_coverage_pct" not in air:
        air["data_coverage_pct"] = pd.NA
    air["data_coverage_pct"] = pd.to_numeric(air["data_coverage_pct"], errors="coerce")
    air["loaded_at"] = pd.Timestamp.now(tz="UTC").tz_localize(None)
    air = (
        air.groupby(
            [
                "station_key",
                "date_key",
                "pollutant_key",
                "original_unit",
                "canonical_unit",
                "value_origin",
                "aggregation",
                "is_demo",
                "is_modelled",
                "source_name",
            ],
            as_index=False,
            dropna=False,
        )
        .agg(
            value=("value", "mean"),
            original_value=("original_value", "mean"),
            data_coverage_pct=("data_coverage_pct", "mean"),
            loaded_at=("loaded_at", "first"),
        )
        .sort_values(["station_key", "date_key", "pollutant_key"])
        .reset_index(drop=True)
    )
    air.insert(0, "air_quality_key", range(1, len(air) + 1))
    air = air[
        [
            "air_quality_key",
            "station_key",
            "date_key",
            "pollutant_key",
            "value",
            "original_value",
            "original_unit",
            "canonical_unit",
            "value_origin",
            "aggregation",
            "data_coverage_pct",
            "is_demo",
            "is_modelled",
            "source_name",
            "loaded_at",
        ]
    ]

    schema_path = settings.root / "sql" / "schema.sql"
    with duckdb.connect(str(settings.db_path)) as connection:
        existing_views = {row[0] for row in connection.execute("SELECT view_name FROM duckdb_views()").fetchall()}
        existing_tables = {row[0] for row in connection.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
        for object_name in ("vw_property_environment", "fact_property", "dim_district"):
            if object_name in existing_views:
                connection.execute(f"DROP VIEW {object_name}")
        drop_order = (
            "fact_air_quality",
            "fact_real_estate_listing",
            "fact_property",
            "dim_pollutant",
            "dim_station",
            "dim_air_quality_category",
            "dim_condition",
            "dim_property_type",
            "dim_date",
            "dim_location",
            "dim_district",
        )
        for table in drop_order:
            if table in existing_tables:
                connection.execute(f"DROP TABLE {table} CASCADE")
        connection.execute(schema_path.read_text(encoding="utf-8"))
        datasets = {
            "location_source": location,
            "date_source": date_dim,
            "property_type_source": property_type,
            "condition_source": condition,
            "category_source": category,
            "station_source": station,
            "pollutant_source": pollutant,
            "listing_source": fact,
            "air_source": air,
        }
        inserts = {
            "dim_location": "location_source",
            "dim_date": "date_source",
            "dim_property_type": "property_type_source",
            "dim_condition": "condition_source",
            "dim_air_quality_category": "category_source",
            "dim_station": "station_source",
            "dim_pollutant": "pollutant_source",
            "fact_real_estate_listing": "listing_source",
            "fact_air_quality": "air_source",
        }
        for source_name, dataset in datasets.items():
            connection.register(source_name, dataset)
        for table, source_name in inserts.items():
            connection.execute(f"INSERT INTO {table} SELECT * FROM {source_name}")
        loaded_listings = connection.execute("SELECT count(*) FROM fact_real_estate_listing").fetchone()[0]
        loaded_air = connection.execute("SELECT count(*) FROM fact_air_quality").fetchone()[0]

    write_json(
        settings.data_dir / "warehouse.metadata.json",
        {
            "job": "load_dwh_star",
            "database": str(settings.db_path),
            "schema": "requirement-compatible DuckDB star with deterministic surrogate keys",
            "fact_real_estate_listing_rows": loaded_listings,
            "fact_air_quality_rows": loaded_air,
            "completed_at": utc_now_iso(),
        },
    )
    return settings.db_path


def main() -> None:
    parser = argparse.ArgumentParser(description="DuckDB csillagséma betöltése")
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args()
    print(run(Settings.from_env(args.root)))


if __name__ == "__main__":
    main()
