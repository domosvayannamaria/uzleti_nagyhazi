"""Adatminőségi ellenőrzések; minden ellenőrzésről JSON-riport készül."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

from greenestate.scope import TARGET_DISTRICT_IDS, district_name_matches
from greenestate.utils import utc_now_iso, write_json

SUPPORTED_AIR_UNITS = {"µg/m³", "µg/m3", "μg/m³", "μg/m3", "ug/m³", "ug/m3"}
SUPPORTED_POLLUTANTS = {"pm25", "pm10", "no2", "o3"}
# A projekt a PM10-re, PM2.5-re és NO2-ra kérdez rá, az ózon opcionális.
REQUIRED_POLLUTANTS = {"pm25", "pm10", "no2"}
# A XIX. és XX. kerület befoglaló téglalapja kis ráhagyással (WGS84).
TARGET_AREA_BBOX = {"lat": (47.40, 47.48), "lon": (19.07, 19.19)}


@dataclass(frozen=True)
class QualityCheck:
    name: str
    passed: bool
    failed_rows: int
    detail: str


def _check(name: str, mask: pd.Series, detail: str) -> QualityCheck:
    failures = int(mask.fillna(True).sum())
    return QualityCheck(name, failures == 0, failures, detail)


def validate_properties(frame: pd.DataFrame) -> list[QualityCheck]:
    required = [
        "listing_id",
        "district_id",
        "district_name",
        "listed_date",
        "property_type",
        "condition",
        "transaction_type",
        "room_count",
        "area_sqm",
        "price_huf",
        "price_per_sqm",
        "latitude",
        "longitude",
    ]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        return [QualityCheck("property_required_columns", False, len(missing), ", ".join(missing))]
    area = pd.to_numeric(frame["area_sqm"], errors="coerce")
    price = pd.to_numeric(frame["price_huf"], errors="coerce")
    unit_price = pd.to_numeric(frame["price_per_sqm"], errors="coerce")
    rooms = pd.to_numeric(frame["room_count"], errors="coerce")
    district = pd.to_numeric(frame["district_id"], errors="coerce")
    latitude = pd.to_numeric(frame["latitude"], errors="coerce")
    longitude = pd.to_numeric(frame["longitude"], errors="coerce")
    transaction = frame["transaction_type"].astype(str).str.lower()
    sale_bad = transaction.eq("sale") & ~unit_price.between(100_000, 5_000_000)
    rent_bad = transaction.eq("rent") & ~unit_price.between(1_000, 30_000)
    district_name_bad = ~pd.Series(
        (
            district_name_matches(district_id, district_name)
            for district_id, district_name in zip(frame["district_id"], frame["district_name"], strict=True)
        ),
        index=frame.index,
    )
    return [
        _check("property_null_keys", frame[required[:7]].isna().any(axis=1), "A listing üzleti kulcsai kötelezők."),
        _check("property_duplicate_listings", frame.duplicated("listing_id", keep=False), "A listing_id egyedi."),
        _check("property_transaction_type", ~transaction.isin({"sale", "rent"}), "sale vagy rent"),
        _check(
            "property_district",
            ~district.isin(TARGET_DISTRICT_IDS) | district.mod(1).ne(0),
            "Csak a 19. és 20. kerület engedélyezett.",
        ),
        _check(
            "property_district_name",
            district_name_bad,
            "A district_id és district_name páros 19/XIX. kerület vagy 20/XX. kerület.",
        ),
        _check("property_area_plausible", ~area.between(10, 1000), "10–1000 m²"),
        _check("property_room_count_plausible", ~rooms.between(0.5, 20), "0,5–20 szoba"),
        _check("property_price_positive", ~(price > 0), "Az ár pozitív."),
        _check(
            "property_coordinates_budapest_bbox",
            ~latitude.between(47.30, 47.70) | ~longitude.between(18.80, 19.40),
            "Budapest körüli WGS84 bbox",
        ),
        _check(
            "property_coordinates_in_target_districts_bbox",
            ~latitude.between(*TARGET_AREA_BBOX["lat"]) | ~longitude.between(*TARGET_AREA_BBOX["lon"]),
            "A koordináta a XIX–XX. kerület befoglaló téglalapjában van.",
        ),
        _check(
            "property_price_per_sqm_purpose_plausible",
            sale_bad | rent_bad | ~transaction.isin({"sale", "rent"}),
            "sale: 100 000–5 000 000 Ft/m²; rent: 1 000–30 000 Ft/m²/hó",
        ),
    ]


def validate_environment(frame: pd.DataFrame) -> list[QualityCheck]:
    required = ["station_id", "measured_at", "pollutant", "value", "unit"]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        return [QualityCheck("environment_required_columns", False, len(missing), ", ".join(missing))]
    values = pd.to_numeric(frame["value"], errors="coerce")
    pollutants = frame["pollutant"].astype(str).str.lower().str.replace(".", "", regex=False)
    dates = pd.to_datetime(frame["measured_at"], errors="coerce", utc=True)
    present_pollutants = set(pollutants.dropna())
    return [
        _check(
            "environment_null_keys",
            frame[["station_id", "measured_at", "pollutant"]].isna().any(axis=1),
            "Állomás, időpont és szennyező kötelező.",
        ),
        _check(
            "environment_supported_pollutants",
            ~pollutants.isin(SUPPORTED_POLLUTANTS),
            "pm25, pm10, no2 vagy o3",
        ),
        QualityCheck(
            "environment_required_pollutants_present",
            REQUIRED_POLLUTANTS.issubset(present_pollutants),
            len(REQUIRED_POLLUTANTS - present_pollutants),
            "A betöltés összességében tartalmaz PM2.5, PM10 és NO2 mérést (O3 opcionális).",
        ),
        _check(
            "environment_unique_station_time_pollutant",
            frame.duplicated(["station_id", "measured_at", "pollutant"], keep=False),
            "Állomás + időpont + szennyező egyedi.",
        ),
        _check("environment_values_plausible", ~values.between(0, 1000), "0–1000 µg/m³"),
        _check("environment_timestamp_valid", dates.isna(), "Érvényes, időzónásítható időpont."),
        _check(
            "environment_supported_unit",
            ~frame["unit"].astype(str).str.strip().isin(SUPPORTED_AIR_UNITS),
            "Támogatott µg/m³ írásmód; más egységhez előzetes konverzió kell.",
        ),
    ]


def validate_stations(frame: pd.DataFrame) -> list[QualityCheck]:
    required = ["station_id", "station_name", "latitude", "longitude"]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        return [QualityCheck("station_required_columns", False, len(missing), ", ".join(missing))]
    latitude = pd.to_numeric(frame["latitude"], errors="coerce")
    longitude = pd.to_numeric(frame["longitude"], errors="coerce")
    return [
        _check("station_null_keys", frame[required].isna().any(axis=1), "Állomáskulcs, név és koordináta kötelező."),
        _check("station_unique", frame.duplicated("station_id", keep=False), "Az állomásazonosító egyedi."),
        _check(
            "station_coordinates_budapest_bbox",
            ~latitude.between(47.30, 47.70) | ~longitude.between(18.80, 19.40),
            "Budapest körüli WGS84 bbox",
        ),
    ]


def validate_green_space(frame: pd.DataFrame) -> list[QualityCheck]:
    required = ["district_id", "district_name", "green_space_share_pct", "source_name", "is_demo", "is_modelled"]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        return [QualityCheck("green_required_columns", False, len(missing), ", ".join(missing))]
    district = pd.to_numeric(frame["district_id"], errors="coerce")
    share = pd.to_numeric(frame["green_space_share_pct"], errors="coerce")
    district_set = set(district.dropna().astype(float))
    expected = {float(item) for item in TARGET_DISTRICT_IDS}
    district_name_bad = ~pd.Series(
        (
            district_name_matches(district_id, district_name)
            for district_id, district_name in zip(frame["district_id"], frame["district_name"], strict=True)
        ),
        index=frame.index,
    )
    return [
        _check(
            "green_district",
            ~district.isin(TARGET_DISTRICT_IDS) | district.mod(1).ne(0),
            "Csak a 19. és 20. kerület engedélyezett.",
        ),
        _check(
            "green_district_name",
            district_name_bad,
            "A district_id és district_name páros 19/XIX. kerület vagy 20/XX. kerület.",
        ),
        _check("green_unique_district", frame.duplicated("district_id", keep=False), "Kerületenként egy sor."),
        _check("green_share_range", ~share.between(0, 100), "0–100 százalék"),
        QualityCheck(
            "green_all_districts",
            district_set == expected,
            len(expected.symmetric_difference(district_set)),
            "Pontosan a 19. és 20. kerület szükséges.",
        ),
    ]


def validate_green_points(frame: pd.DataFrame) -> list[QualityCheck]:
    required = ["latitude", "longitude", "green_share_300m_pct", "green_share_500m_pct", "nearest_park_forest_m"]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        return [QualityCheck("green_points_required_columns", False, len(missing), ", ".join(missing))]
    shares = frame[["green_share_300m_pct", "green_share_500m_pct"]].apply(pd.to_numeric, errors="coerce")
    distance = pd.to_numeric(frame["nearest_park_forest_m"], errors="coerce")
    return [
        _check("green_points_share_range", ~shares.apply(lambda col: col.between(0, 100)).all(axis=1), "0–100 %"),
        _check("green_points_distance_range", ~distance.between(0, 5000), "0–5000 m"),
        _check(
            "green_points_unique_location",
            frame.round({"latitude": 6, "longitude": 6}).duplicated(["latitude", "longitude"], keep=False),
            "Egy pont egyszer szerepel.",
        ),
    ]


def assert_quality(checks: Iterable[QualityCheck], report_path: Path, stage: str) -> None:
    result = list(checks)
    payload = {
        "stage": stage,
        "checked_at": utc_now_iso(),
        "passed": all(item.passed for item in result),
        "checks": [asdict(item) for item in result],
    }
    write_json(report_path, payload)
    failed = [item for item in result if not item.passed]
    if failed:
        summary = "; ".join(f"{item.name}: {item.failed_rows}" for item in failed)
        raise ValueError(f"Adatminőségi ellenőrzés sikertelen ({stage}): {summary}")
