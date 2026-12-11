"""2. job: levegőminőségi és zöldfelületi adatok betöltése.

Levegő: alapesetben a HungaroMet OLM 2024-es éves átlagai 11 budapesti
állomásra (data/input/air_olm_2024.json). A --live kapcsolóval az OpenAQ v3
API-ból töltjük le a napi átlagokat (ehhez OPENAQ_API_KEY kell).
Demo módban szintetikus adatot használunk.

Zöld: két OpenStreetMap-alapú bemenet, a kerületi zöldarány (green_space.csv)
és a lakások körüli 300/500 m-es zöldarány (green_points.csv).
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from greenestate.config import Settings
from greenestate.quality import (
    assert_quality,
    validate_environment,
    validate_green_points,
    validate_green_space,
    validate_stations,
)
from greenestate.utils import sha256_file, snapshot_file, update_manifest, utc_now_iso, write_json

API_BASE = "https://api.openaq.org/v3"
# Az egész várost lekérjük, hogy a legközelebbi állomás keresésénél
# minden irányban legyen jelölt.
BUDAPEST_BBOX = "18.90,47.34,19.34,47.62"
SUPPORTED_POLLUTANTS = {"pm25", "pm10", "no2", "o3"}
REQUEST_PAUSE_SECONDS = 1.1  # OpenAQ ingyenes keret: 60 kérés percenként


RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
WINDOW_DAYS = 90  # egy teljes év egyben időtúllépést okoz, ezért 90 napos részletekben kérjük


def _get_json(url: str, params: dict[str, Any], api_key: str | None) -> dict[str, Any]:
    """GET kérés újrapróbálással: hiba esetén egyre hosszabb várakozás után újra próbálja."""
    headers = {"Accept": "application/json", "User-Agent": "ketkerulet-bi/0.3 (BME egyetemi projekt)"}
    if api_key:
        headers["X-API-Key"] = api_key
    last_error: Exception | None = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=(10, 90))
        except (requests.Timeout, requests.ConnectionError) as error:
            last_error = error
        else:
            if response.status_code == 401:
                raise PermissionError("Az OpenAQ v3 API kulcsot kér: állítsd be az OPENAQ_API_KEY környezeti változót.")
            if response.status_code not in RETRY_STATUSES:
                response.raise_for_status()
                return response.json()
            last_error = requests.HTTPError(f"{response.status_code} {response.reason}", response=response)
            reset = response.headers.get("x-ratelimit-reset") or response.headers.get("Retry-After")
            if response.status_code == 429 and reset and str(reset).isdigit():
                time.sleep(min(int(reset), 60) + 1)
                continue
        if attempt < MAX_ATTEMPTS - 1:
            time.sleep(2 ** (attempt + 1))
    raise requests.HTTPError(f"OpenAQ kérés {MAX_ATTEMPTS} próbálkozás után is sikertelen: {url} ({last_error})")


def _curate_locations(results: list[dict[str, Any]], radius_km: float = 0.3) -> tuple[list, list]:
    """Kiszűri a mozgó mérőkocsikat és a duplikált állomásokat.

    Az OpenAQ sok magyar állomást kétszer listáz: a hazai szolgáltatótól és az
    EEA-adatbázisból is. Ha az EEA-s példány radius_km távolságon belül van egy
    hazai állomástól, elhagyjuk, különben az a hely kétszeres súlyt kapna.
    A mozgó egységeknek nincs állandó helyük, ezért azokat is kiszűrjük.
    """
    from greenestate.utils import haversine_km

    def coords(item: dict[str, Any]) -> tuple[float | None, float | None]:
        point = item.get("coordinates") or {}
        return point.get("latitude"), point.get("longitude")

    def provider(item: dict[str, Any]) -> str:
        return str((item.get("provider") or {}).get("name", ""))

    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for item in results:
        name = str(item.get("name") or "")
        lat, lon = coords(item)
        reason = None
        if "mobil" in name.lower() or lat is None or lon is None:
            reason = "mobil_vagy_koordinata_nelkuli"
        elif provider(item) == "EEA":
            for other in results:
                other_lat, other_lon = coords(other)
                if (
                    other is not item
                    and provider(other) not in {"", "EEA"}
                    and other_lat is not None
                    and other_lon is not None
                    and haversine_km(lat, lon, other_lat, other_lon) <= radius_km
                ):
                    reason = f"eea_duplikatum:{other.get('name')}"
                    break
        if reason:
            dropped.append({"location_id": item.get("id"), "name": name, "reason": reason})
        else:
            kept.append(item)
    return kept, dropped


def _windows(start: datetime, end: datetime, window_days: int = WINDOW_DAYS) -> list[tuple[datetime, datetime]]:
    windows = []
    cursor = start
    while cursor < end:
        upper = min(cursor + timedelta(days=window_days), end)
        windows.append((cursor, upper))
        cursor = upper
    return windows


def _parameter_name(sensor: dict[str, Any]) -> str:
    parameter = sensor.get("parameter") or {}
    return str(parameter.get("name", "")).lower().replace(".", "").replace("_", "")


def _extract_live(
    api_key: str | None,
    days: int = 365,
    pause: float = 0.0,
    failures: list[dict[str, Any]] | None = None,
    monitors_only: bool = True,
    cleaning: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Letölti a budapesti referencia-állomások napi átlagait.

    Ha egy szenzor újrapróbálás után is hibát ad, kihagyjuk és a failures
    listába írjuk, így nem áll le miatta az egész pipeline.
    """
    if not api_key:
        raise PermissionError(
            "Élő OpenAQ futáshoz OPENAQ_API_KEY szükséges (ingyenes: https://explore.openaq.org/register)."
        )
    failures = failures if failures is not None else []
    cleaning = cleaning if cleaning is not None else {}
    results: list[dict[str, Any]] = []
    for page in range(1, 21):
        batch = _get_json(f"{API_BASE}/locations", {"bbox": BUDAPEST_BBOX, "limit": 100, "page": page}, api_key)
        results.extend(batch.get("results", []))
        if len(batch.get("results", [])) < 100:
            break
    if monitors_only and any(item.get("isMonitor") for item in results):
        # csak referencia-állomások; az olcsó szenzorok pontatlanabbak
        results = [item for item in results if item.get("isMonitor")]
    results, dropped_stations = _curate_locations(results)
    locations = {"results": results}
    stations: list[dict[str, Any]] = []
    measurements: list[dict[str, Any]] = []
    end = datetime.now(UTC).replace(microsecond=0)
    windows = _windows(end - timedelta(days=days), end)
    jobs = [
        (location, sensor, _parameter_name(sensor))
        for location in locations.get("results", [])
        for sensor in location.get("sensors") or []
        if _parameter_name(sensor) in SUPPORTED_POLLUTANTS
    ]
    print(f"OpenAQ: {len(locations.get('results', []))} állomás, {len(jobs)} szenzor, {len(windows)} időablak")
    for location in locations.get("results", []):
        coordinates = location.get("coordinates") or {}
        station_id = f"OAQ-{location.get('id')}"
        stations.append(
            {
                "station_id": station_id,
                "station_name": location.get("name") or station_id,
                "latitude": coordinates.get("latitude"),
                "longitude": coordinates.get("longitude"),
                "provider": (location.get("provider") or {}).get("name", "OpenAQ provider"),
            }
        )
    for index, (location, sensor, parameter) in enumerate(jobs, start=1):
        station_id = f"OAQ-{location.get('id')}"
        unit = (sensor.get("parameter") or {}).get("units", "µg/m³")
        print(f"  [{index}/{len(jobs)}] {location.get('name')} – {parameter}", flush=True)
        for window_start, window_end in windows:
            if pause:
                time.sleep(pause)
            try:
                payload = _get_json(
                    f"{API_BASE}/sensors/{sensor['id']}/days",
                    # a /days végpont csak date_from/date_to szűrőt fogad el (datetime_* nem működik)
                    {
                        "date_from": window_start.date().isoformat(),
                        "date_to": window_end.date().isoformat(),
                        "limit": 1000,
                    },
                    api_key,
                )
            except requests.RequestException as error:
                failures.append(
                    {
                        "sensor_id": sensor.get("id"),
                        "station_id": station_id,
                        "pollutant": parameter,
                        "window": [window_start.isoformat(), window_end.isoformat()],
                        "error": str(error),
                    }
                )
                print(f"    kihagyva ({window_start.date()}–{window_end.date()}): {error}", flush=True)
                continue
            for item in payload.get("results", []):
                period = item.get("period") or {}
                coverage = (item.get("coverage") or {}).get("percentComplete")
                measurements.append(
                    {
                        "station_id": station_id,
                        "measured_at": (period.get("datetimeFrom") or {}).get("utc"),
                        "pollutant": parameter,
                        "value": item.get("value"),
                        "unit": unit,
                        "aggregation": "daily_mean",
                        "data_coverage_pct": coverage,
                        "meets_85pct_coverage": None if coverage is None else float(coverage) >= 75.0,
                        "is_demo": False,
                        "is_modelled": False,
                    }
                )
    window_start_text = windows[0][0].date().isoformat() if windows else ""
    null_values = sum(item["value"] is None for item in measurements)
    out_of_window = sum(str(item["measured_at"])[:10] < window_start_text for item in measurements)
    measurements = [
        item
        for item in measurements
        if item["value"] is not None
        and float(item["value"]) >= 0
        and str(item["measured_at"])[:10] >= window_start_text
    ]
    cleaning.update(
        {
            "dropped_stations": dropped_stations,
            "null_values_dropped": null_values,
            "out_of_window_dropped": out_of_window,
        }
    )
    print(
        f"Tisztítás: {len(dropped_stations)} állomás kizárva, {null_values} üres érték és "
        f"{out_of_window} időablakon kívüli rekord eldobva."
    )
    if not stations or not measurements:
        raise ValueError("Az OpenAQ v3 nem adott használható budapesti méréseket.")
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in measurements:
        unique[(item["station_id"], item["pollutant"], str(item["measured_at"]))] = item
    measurements = list(unique.values())
    measured_station_ids = {item["station_id"] for item in measurements}
    stations = [item for item in stations if item["station_id"] in measured_station_ids]
    if failures:
        print(f"Figyelem: {len(failures)} szenzor-időablak lekérése sikertelen, ezek kimaradtak.")
    return stations, measurements


def _extract_file(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Hiányzó levegőminőségi bemenet: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    meta = {key: value for key, value in payload.items() if key not in {"stations", "measurements"}}
    return payload.get("stations", []), payload.get("measurements", []), meta


def run(
    settings: Settings,
    live: bool | None = None,
    fallback: Path | None = None,
    green_source: Path | None = None,
    demo: bool = False,
    days: int = 365,
) -> tuple[Path, Path, Path]:
    settings.ensure_directories()
    use_live = settings.openaq_live if live is None else live
    if use_live:
        failures: list[dict[str, Any]] = []
        cleaning: dict[str, Any] = {}
        stations, measurements = _extract_live(
            settings.openaq_api_key, days=days, pause=REQUEST_PAUSE_SECONDS, failures=failures, cleaning=cleaning
        )
        raw_air_path = settings.raw_dir / "openaq_live_snapshot.json"
        write_json(raw_air_path, {"stations": stations, "measurements": measurements})
        air_snapshot = {
            "file": raw_air_path.name,
            "sha256": sha256_file(raw_air_path),
            "bytes": raw_air_path.stat().st_size,
            "captured_at": utc_now_iso(),
        }
        source_name = "openaq_v3_live_daily"
        source_meta = {"source_url": API_BASE, "days": days, "failed_requests": failures, "cleaning": cleaning}
    else:
        default = settings.demo_dir / "openaq_fallback.json" if demo else settings.input_dir / "air_olm_2024.json"
        air_source_path = fallback or default
        stations, measurements, source_meta = _extract_file(air_source_path)
        raw_air_path = settings.raw_dir / f"air_snapshot_{air_source_path.stem}.json"
        air_snapshot = snapshot_file(air_source_path, raw_air_path)
        source_name = "synthetic_offline_air_demo" if demo else "hungaromet_olm_2024_annual_mean"

    station_frame = pd.DataFrame(stations)
    measurement_frame = pd.DataFrame(measurements)
    assert_quality(validate_stations(station_frame), settings.quality_dir / "extract_stations.json", "extract_stations")
    assert_quality(validate_environment(measurement_frame), settings.quality_dir / "extract_air.json", "extract_air")
    for column in ("latitude", "longitude"):
        station_frame[column] = pd.to_numeric(station_frame[column], errors="coerce")
    if "provider" not in station_frame:
        station_frame["provider"] = "synthetic_demo" if demo else "unknown"
    station_frame["provider"] = station_frame["provider"].fillna("unknown")
    for column, default_value in (
        ("aggregation", "observation"),
        ("data_coverage_pct", pd.NA),
        ("meets_85pct_coverage", pd.NA),
    ):
        if column not in measurement_frame:
            measurement_frame[column] = default_value
    measurement_frame["original_value"] = pd.to_numeric(measurement_frame["value"], errors="coerce")
    measurement_frame["value"] = measurement_frame["original_value"]
    measurement_frame["original_unit"] = measurement_frame["unit"].astype(str).str.strip()
    measurement_frame["canonical_unit"] = "µg/m³"
    measurement_frame["pollutant"] = (
        measurement_frame["pollutant"].astype(str).str.lower().str.replace(".", "", regex=False)
    )
    measurement_frame["source_name"] = source_name
    measurement_frame["extracted_at"] = utc_now_iso()

    green_path = green_source or (settings.demo_dir if demo else settings.input_dir) / "green_space.csv"
    if not green_path.exists():
        raise FileNotFoundError(f"Hiányzó zöldfelület CSV: {green_path}")
    green_snapshot = snapshot_file(green_path, settings.raw_dir / "green_space_snapshot.csv")
    green_frame = pd.read_csv(settings.raw_dir / "green_space_snapshot.csv")
    green_frame["district_id"] = pd.to_numeric(green_frame["district_id"], errors="coerce")
    green_frame["green_space_share_pct"] = pd.to_numeric(green_frame["green_space_share_pct"], errors="coerce")
    assert_quality(validate_green_space(green_frame), settings.quality_dir / "extract_green.json", "extract_green")
    green_frame["extracted_at"] = utc_now_iso()

    points_path = settings.input_dir / "green_points.csv"
    points_output = settings.staging_dir / "green_points.csv"
    if not demo and points_path.exists():
        snapshot_file(points_path, settings.raw_dir / "green_points_snapshot.csv")
        points = pd.read_csv(points_path)
        assert_quality(
            validate_green_points(points), settings.quality_dir / "extract_green_points.json", "green_points"
        )
        points.to_csv(points_output, index=False)
    else:
        points_output.unlink(missing_ok=True)

    station_output = settings.staging_dir / "stations.csv"
    measurement_output = settings.staging_dir / "measurements.csv"
    green_output = settings.staging_dir / "green_space.csv"
    station_frame.to_csv(station_output, index=False)
    measurement_frame.to_csv(measurement_output, index=False)
    green_frame.to_csv(green_output, index=False)
    metadata = {
        "job": "extract_air_environment",
        "air_source": source_name,
        "air_source_meta": source_meta,
        "green_source": str(green_path),
        "stations": int(len(station_frame)),
        "measurements": int(len(measurement_frame)),
        "pollutants": sorted(measurement_frame["pollutant"].unique().tolist()),
        "green_rows": int(len(green_frame)),
        "green_point_rows": int(len(pd.read_csv(points_output))) if points_output.exists() else 0,
        "live": bool(use_live),
        "api_key_configured": bool(settings.openaq_api_key),
        "completed_at": utc_now_iso(),
    }
    write_json(settings.staging_dir / "air_environment.metadata.json", metadata)
    update_manifest(settings.raw_dir, "air", {**air_snapshot, **metadata, "is_demo": bool(demo and not use_live)})
    update_manifest(
        settings.raw_dir,
        "green_space",
        {
            **green_snapshot,
            "source": str(green_path),
            "is_demo": bool(green_frame["is_demo"].astype(str).eq("True").all()),
        },
    )
    return station_output, measurement_output, green_output


def main() -> None:
    parser = argparse.ArgumentParser(description="Levegő- és zöldfelületi adatok kinyerése")
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--live", action="store_true", help="Élő OpenAQ v3 API (OPENAQ_API_KEY kell)")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--fallback", type=Path, default=None)
    parser.add_argument("--green-source", type=Path, default=None)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env(args.root)
    print(*(str(path) for path in run(settings, args.live, args.fallback, args.green_source, args.demo, args.days)))


if __name__ == "__main__":
    main()
