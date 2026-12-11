"""1. job: lakáshirdetések betöltése, mentése, egységesítése és ellenőrzése.

Valós módban beolvassa az összes Apify JSON-exportot a data/input/apify
mappából, a geocode_cache.csv alapján koordinátát rendel hozzájuk, és az
eredményt a staging/properties.csv-be írja. A nem valódi lakáshirdetések
(pl. szobakiadás) okkal együtt a quality/excluded_listings.csv-be kerülnek.
Demo módban a szintetikus CSV-ből dolgozik.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from greenestate.config import Settings
from greenestate.quality import assert_quality, validate_properties
from greenestate.sources import ingatlan_apify
from greenestate.utils import snapshot_file, update_manifest, utc_now_iso, write_json

REQUIRED_COLUMNS = {
    "listing_id",
    "district_id",
    "district_name",
    "listed_date",
    "transaction_type",
    "property_type",
    "condition",
    "room_count",
    "area_sqm",
    "price_huf",
    "latitude",
    "longitude",
}


def _apify_sources(settings: Settings, source: Path | None) -> list[Path]:
    location = source or settings.apify_dir
    if location.is_file():
        return [location]
    paths = sorted(location.glob("*.json"))
    if not paths:
        raise FileNotFoundError(
            f"Nincs Apify JSON export itt: {location}. Tedd ide az ingatlan.com-scraper exportjait, "
            "vagy futtasd demo módban: ketkerulet all --demo"
        )
    return paths


def _run_apify(settings: Settings, source: Path | None) -> tuple[pd.DataFrame, dict]:
    sources = _apify_sources(settings, source)
    snapshots = {}
    raw_dir = settings.raw_dir / "apify"
    for path in sources:
        snapshots[path.name] = snapshot_file(path, raw_dir / path.name)
    raw = ingatlan_apify.read_exports(raw_dir / path.name for path in sources)
    geocode_path = settings.input_dir / "geocode_cache.csv"
    geocodes = pd.read_csv(geocode_path) if geocode_path.exists() else None
    if geocode_path.exists():
        snapshots[geocode_path.name] = snapshot_file(geocode_path, settings.raw_dir / geocode_path.name)
    listings = ingatlan_apify.normalize(raw, geocodes)
    kept, excluded = ingatlan_apify.split_clean(listings)
    excluded.to_csv(settings.quality_dir / "excluded_listings.csv", index=False)
    metadata = {
        "source_class": "real_listing_export",
        "source_files": [path.name for path in sources],
        "raw_rows": int(len(raw)),
        "unique_rows": int(len(listings)),
        "excluded_rows": int(len(excluded)),
        "excluded_by_reason": excluded["exclusion_reason"].str.split(";").explode().value_counts().to_dict()
        if len(excluded)
        else {},
        "geocode_levels": kept["geocode_level"].value_counts().to_dict(),
        "snapshots": snapshots,
    }
    return kept, metadata


def _run_csv(settings: Settings, source: Path | None) -> tuple[pd.DataFrame, dict]:
    source_path = source or settings.demo_dir / "real_estate.csv"
    if not source_path.exists():
        raise FileNotFoundError(f"Hiányzó ingatlan CSV: {source_path}. Futtasd: ketkerulet generate-demo")
    raw_path = settings.raw_dir / "real_estate_snapshot.csv"
    snapshot = snapshot_file(source_path, raw_path)
    frame = pd.read_csv(raw_path)
    missing = REQUIRED_COLUMNS - set(frame.columns)
    if missing:
        raise ValueError(f"Hiányzó CSV oszlopok: {', '.join(sorted(missing))}")
    frame["listed_date"] = pd.to_datetime(frame["listed_date"], errors="coerce").dt.date
    frame["transaction_type"] = frame["transaction_type"].astype(str).str.lower().str.strip()
    if "price_per_sqm" not in frame:
        frame["price_per_sqm"] = frame["price_huf"] / frame["area_sqm"]
    defaults = {
        "source_name": source_path.name,
        "is_demo": False,
        "is_modelled": False,
        "geocode_level": "demo_point",
        "location_is_approximate": False,
        "is_new_build": frame["condition"].astype(str).eq("új építésű"),
        "room_category": pd.to_numeric(frame["room_count"], errors="coerce").map(ingatlan_apify.room_category),
        "street": "",
        "url": "",
    }
    for column, value in defaults.items():
        if column not in frame:
            frame[column] = value
    return frame, {"source_class": "synthetic_demo" if bool(frame["is_demo"].all()) else "user_csv", **snapshot}


def run(settings: Settings, source: Path | None = None, demo: bool = False) -> Path:
    settings.ensure_directories()
    frame, extra = _run_csv(settings, source) if demo else _run_apify(settings, source)
    for column in ("district_id", "room_count", "area_sqm", "price_huf", "price_per_sqm", "latitude", "longitude"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["extracted_at"] = utc_now_iso()
    assert_quality(validate_properties(frame), settings.quality_dir / "extract_real_estate.json", "extract_real_estate")
    output = settings.staging_dir / "properties.csv"
    frame.to_csv(output, index=False)
    metadata = {
        "job": "extract_real_estate",
        "mode": "demo_csv" if demo else "apify_json",
        "output": str(output),
        "rows": int(len(frame)),
        "rows_by_district_and_type": {
            f"{district}/{transaction}": int(count)
            for (district, transaction), count in frame.groupby(["district_id", "transaction_type"]).size().items()
        },
        "is_demo": bool(pd.Series(frame["is_demo"]).astype(str).str.lower().eq("true").all()),
        "completed_at": utc_now_iso(),
        **extra,
    }
    write_json(settings.staging_dir / "properties.metadata.json", metadata)
    update_manifest(settings.raw_dir, "real_estate", metadata)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingatlanhirdetések kinyerése")
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--source", type=Path, default=None, help="Apify JSON fájl vagy mappa (demo: CSV)")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    print(run(Settings.from_env(args.root), args.source, args.demo))


if __name__ == "__main__":
    main()
