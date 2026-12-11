"""Szintetikus demo-adatok (csak teszteléshez és bemutatáshoz)."""

from __future__ import annotations

import argparse
import random
from datetime import date
from pathlib import Path

import pandas as pd

from greenestate.config import Settings
from greenestate.scope import TARGET_DISTRICTS
from greenestate.utils import write_json

DISTRICTS: tuple[tuple[int, str, float, float], ...] = tuple(
    (district.district_id, district.district_name, district.latitude, district.longitude)
    for district in TARGET_DISTRICTS.values()
)

STATIONS: tuple[tuple[str, str, float, float], ...] = (
    ("HU-BP-001", "Széna tér", 47.5072, 19.0260),
    ("HU-BP-002", "Erzsébet tér", 47.4975, 19.0537),
    ("HU-BP-003", "Teleki tér", 47.4922, 19.0992),
    ("HU-BP-004", "Kőbánya", 47.4824, 19.1547),
    ("HU-BP-005", "Újpest", 47.5609, 19.0893),
    ("HU-BP-006", "Budatétény", 47.4078, 19.0101),
    ("HU-BP-007", "Pestszentlőrinc", 47.4304, 19.1810),
    ("HU-BP-008", "Csepel", 47.4210, 19.0701),
)

DATES = tuple(date(2024, month, 15).isoformat() for month in range(1, 7))
PROPERTY_TYPES = ("lakás", "családi ház", "sorház", "garzon")
CONDITIONS = ("új építésű", "jó", "felújítandó")
TRANSACTION_TYPES = ("sale", "rent")


def generate_demo_data(settings: Settings, seed: int = 202405) -> tuple[Path, Path, Path]:
    """Létrehozza a demo hirdetés-, levegő- és zöldbemeneteket (minden futáskor ugyanazokat)."""
    settings.ensure_directories()
    rng = random.Random(seed)
    rows: list[dict[str, object]] = []
    central = {1, 2, 5, 6, 7, 11, 12, 13}
    type_adjustment = {"lakás": 1.0, "családi ház": 0.90, "sorház": 0.86, "garzon": 1.10}
    condition_adjustment = {"új építésű": 1.22, "jó": 1.0, "felújítandó": 0.78}
    area_base = {"lakás": 67, "családi ház": 145, "sorház": 105, "garzon": 34}
    room_base = {"lakás": 3.0, "családi ház": 5.0, "sorház": 4.0, "garzon": 1.0}
    listing_number = 0
    for district_id, district_name, latitude, longitude in DISTRICTS:
        district_sale_price = (1_050_000 if district_id in central else 760_000) + (24 - district_id) * 7_500
        for month_index, listed_date in enumerate(DATES):
            for type_index, property_type in enumerate(PROPERTY_TYPES):
                for transaction_type in TRANSACTION_TYPES:
                    listing_number += 1
                    condition = CONDITIONS[(district_id + month_index + type_index) % len(CONDITIONS)]
                    area = round(area_base[property_type] * rng.uniform(0.72, 1.32), 1)
                    sale_unit_price = (
                        district_sale_price
                        * type_adjustment[property_type]
                        * condition_adjustment[condition]
                        * (1 + month_index * 0.012)
                        * rng.uniform(0.94, 1.06)
                    )
                    unit_price = sale_unit_price if transaction_type == "sale" else sale_unit_price / 210
                    price_per_sqm = round(unit_price)
                    room_count = max(1.0, round(room_base[property_type] + rng.choice((-0.5, 0, 0.5)), 1))
                    rows.append(
                        {
                            "listing_id": f"DEMO-{listing_number:05d}",
                            "district_id": district_id,
                            "district_name": district_name,
                            "listed_date": listed_date,
                            "transaction_type": transaction_type,
                            "property_type": property_type,
                            "condition": condition,
                            "room_count": room_count,
                            "area_sqm": area,
                            "price_huf": round(area * price_per_sqm),
                            "price_per_sqm": price_per_sqm,
                            "latitude": round(latitude + rng.uniform(-0.008, 0.008), 6),
                            "longitude": round(longitude + rng.uniform(-0.010, 0.010), 6),
                            "source_name": "synthetic_demo_generator",
                            "is_demo": True,
                            "is_modelled": True,
                            "generated_at": "2024-07-01T00:00:00+00:00",
                        }
                    )
    properties_path = settings.demo_dir / "real_estate.csv"
    pd.DataFrame(rows).to_csv(properties_path, index=False)

    stations = [
        {"station_id": station_id, "station_name": name, "latitude": lat, "longitude": lon}
        for station_id, name, lat, lon in STATIONS
    ]
    measurements: list[dict[str, object]] = []
    definitions = (("pm25", 13.0), ("pm10", 22.0), ("no2", 27.0), ("o3", 42.0))
    for station_index, (station_id, _, _, _) in enumerate(STATIONS):
        for month_index, measured_date in enumerate(DATES):
            seasonal = abs(month_index - 2.5)
            for pollutant, base in definitions:
                offset = {
                    "pm25": seasonal * 1.8,
                    "pm10": seasonal * 2.2,
                    "no2": seasonal,
                    "o3": -seasonal * 2.0,
                }[pollutant]
                value = round(base + station_index * 1.7 + offset + rng.uniform(-1.2, 1.2), 2)
                measurements.append(
                    {
                        "station_id": station_id,
                        "measured_at": f"{measured_date}T12:00:00+00:00",
                        "pollutant": pollutant,
                        "value": max(value, 0.0),
                        "unit": "µg/m³",
                        "is_demo": True,
                        "is_modelled": True,
                    }
                )
    fallback_path = settings.demo_dir / "openaq_fallback.json"
    write_json(
        fallback_path,
        {
            "meta": {
                "source": "synthetic OpenAQ-v3-shaped offline demo; not an OpenAQ observation",
                "generated_at": "2024-07-01T00:00:00+00:00",
                "is_demo": True,
                "is_modelled": True,
            },
            "stations": stations,
            "measurements": measurements,
        },
    )

    green_rows = []
    for district_id, district_name, _, _ in DISTRICTS:
        green_rows.append(
            {
                "district_id": district_id,
                "district_name": district_name,
                "green_space_share_pct": round(12 + ((district_id * 17) % 43) + rng.uniform(-2, 2), 1),
                "source_name": "synthetic_demo_green_space",
                "is_demo": True,
                "is_modelled": True,
            }
        )
    green_path = settings.demo_dir / "green_space.csv"
    pd.DataFrame(green_rows).to_csv(green_path, index=False)
    return properties_path, fallback_path, green_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Determinisztikus budapesti demo-adatok létrehozása")
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--seed", type=int, default=202405)
    args = parser.parse_args()
    paths = generate_demo_data(Settings.from_env(args.root), args.seed)
    print("Demo-adatok elkészültek:", *(str(path) for path in paths))


if __name__ == "__main__":
    main()
