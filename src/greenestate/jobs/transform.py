"""3. job: tisztítás és térbeli összekapcsolás (hirdetés + levegő + zöld).

Minden hirdetéshez szennyezőanyagonként a legközelebbi olyan állomást
rendeljük, amelyik azt a szennyezőt méri (Haversine-távolság, WGS84
koordináták). Erre azért van szükség, mert nem minden állomás mér
PM2.5-öt vagy NO2-t.

Ha van aznapi mérés, azt használjuk, ha nincs, az állomás időszaki átlagát
(az OLM éves átlagoknál mindig ez történik). Hogy melyik eset volt, azt
szennyezőnként eltároljuk.

Ellenőrzésként a három legközelebbi állomás távolsággal súlyozott átlagát
(IDW) is kiszámoljuk, ezek a *_idw oszlopok.

A zöldfelület kétféleképpen kerül a hirdetéshez: a kerületi zöldarány,
valamint a lakás körüli 300/500 m-es zöldarány és a legközelebbi park távolsága.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from greenestate.config import Settings
from greenestate.quality import (
    assert_quality,
    validate_environment,
    validate_green_space,
    validate_properties,
    validate_stations,
)
from greenestate.utils import haversine_km, utc_now_iso, write_json

POLLUTANTS = ("pm25", "pm10", "no2", "o3")
IDW_NEIGHBOURS = 3
CATEGORY_LIMITS = {
    "pm25": (10.0, 20.0, 35.0),
    "pm10": (20.0, 40.0, 70.0),
    "no2": (40.0, 90.0, 120.0),
    "o3": (60.0, 100.0, 140.0),
}
CATEGORY_NAMES = ("low", "moderate", "high", "very_high")
POINT_COLUMNS = ("green_share_300m_pct", "green_share_500m_pct", "nearest_park_forest_m")


def _as_bool(series: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(series):
        return series.fillna(False)
    return series.astype(str).str.lower().isin({"true", "1", "yes"})


def educational_air_category(row: pd.Series) -> str:
    """Levegőminőségi kategória: a mért szennyezők közül a legrosszabb sávot adja vissza."""
    severity = 0
    for pollutant, limits in CATEGORY_LIMITS.items():
        value = pd.to_numeric(pd.Series([row.get(pollutant)]), errors="coerce").iloc[0]
        if pd.isna(value):
            continue
        severity = max(severity, sum(float(value) > limit for limit in limits))
    return CATEGORY_NAMES[severity]


def _distance_matrix(properties: pd.DataFrame, stations: pd.DataFrame) -> np.ndarray:
    matrix = np.empty((len(properties), len(stations)))
    for i, (lat, lon) in enumerate(zip(properties["latitude"], properties["longitude"], strict=True)):
        for j, (s_lat, s_lon) in enumerate(zip(stations["latitude"], stations["longitude"], strict=True)):
            matrix[i, j] = haversine_km(float(lat), float(lon), float(s_lat), float(s_lon))
    return matrix


def _nearest_station(properties: pd.DataFrame, stations: pd.DataFrame) -> pd.DataFrame:
    """Az összességében legközelebbi állomás (a csillagséma állomás-dimenziójához)."""
    if stations.empty:
        raise ValueError("A térbeli kapcsoláshoz legalább egy állomás szükséges.")
    ordered = stations.sort_values("station_id").reset_index(drop=True)
    distances = _distance_matrix(properties, ordered)
    index = distances.argmin(axis=1)
    nearest = ordered.iloc[index].reset_index(drop=True)
    return properties.reset_index(drop=True).join(
        pd.DataFrame(
            {
                "station_id": nearest["station_id"].astype(str),
                "station_name": nearest["station_name"],
                "station_latitude": nearest["latitude"],
                "station_longitude": nearest["longitude"],
                "station_distance_km": distances[np.arange(len(properties)), index].round(3),
            }
        )
    )


def _pollutant_assignment(
    result: pd.DataFrame,
    stations: pd.DataFrame,
    measurements: pd.DataFrame,
    pollutant: str,
) -> pd.DataFrame:
    subset = measurements[measurements["pollutant"].eq(pollutant)]
    columns = {
        pollutant: np.nan,
        f"{pollutant}_station_id": None,
        f"{pollutant}_station_distance_km": np.nan,
        f"{pollutant}_value_origin": "unavailable_in_network",
        f"{pollutant}_idw": np.nan,
    }
    output = pd.DataFrame(columns, index=result.index)
    if subset.empty:
        return output
    period_mean = subset.groupby("station_id")["value"].mean()
    same_day = subset.groupby(["station_id", "measurement_date"])["value"].mean()
    candidates = stations[stations["station_id"].isin(period_mean.index)].sort_values("station_id")
    candidates = candidates.reset_index(drop=True)
    distances = _distance_matrix(result, candidates)
    order = np.argsort(distances, axis=1, kind="stable")
    nearest_index = order[:, 0]
    station_ids = candidates["station_id"].to_numpy()[nearest_index]
    nearest_distance = distances[np.arange(len(result)), nearest_index]
    values, origins = [], []
    for station_id, listed_date in zip(station_ids, result["listed_date"], strict=True):
        key = (station_id, listed_date)
        if key in same_day.index:
            values.append(float(same_day.loc[key]))
            origins.append("same_day_station_average")
        else:
            values.append(float(period_mean.loc[station_id]))
            origins.append("station_period_average")
    k = min(IDW_NEIGHBOURS, len(candidates))
    neighbour_index = order[:, :k]
    neighbour_distance = np.take_along_axis(distances, neighbour_index, axis=1).clip(min=0.05)
    weights = 1.0 / neighbour_distance**2
    neighbour_values = period_mean.reindex(candidates["station_id"]).to_numpy()[neighbour_index]
    output[pollutant] = values
    output[f"{pollutant}_station_id"] = station_ids
    output[f"{pollutant}_station_distance_km"] = nearest_distance.round(3)
    output[f"{pollutant}_value_origin"] = origins
    output[f"{pollutant}_idw"] = ((weights * neighbour_values).sum(axis=1) / weights.sum(axis=1)).round(2)
    return output


def _attach_green_points(result: pd.DataFrame, points_path: Path, tolerance_deg: float = 1e-5) -> pd.DataFrame:
    """Pontszintű zöldmutatók hozzárendelése a legközelebbi ponthoz (kb. 1 m-es tűréssel)."""
    result = result.copy()
    for column in POINT_COLUMNS:
        result[column] = np.nan
    if not points_path.exists():
        return result
    points = pd.read_csv(points_path)
    lat_diff = result["latitude"].to_numpy()[:, None] - points["latitude"].to_numpy()[None, :]
    lon_diff = result["longitude"].to_numpy()[:, None] - points["longitude"].to_numpy()[None, :]
    distance = np.hypot(lat_diff, lon_diff)
    nearest = distance.argmin(axis=1)
    matched = distance[np.arange(len(result)), nearest] <= tolerance_deg
    for column in POINT_COLUMNS:
        values = points[column].to_numpy(dtype=float)[nearest]
        result[column] = np.where(matched, values, np.nan)
    return result


def run(settings: Settings) -> Path:
    settings.ensure_directories()
    paths = {
        "property": settings.staging_dir / "properties.csv",
        "station": settings.staging_dir / "stations.csv",
        "measurement": settings.staging_dir / "measurements.csv",
        "green": settings.staging_dir / "green_space.csv",
    }
    for path in paths.values():
        if not path.exists():
            raise FileNotFoundError(f"Hiányzó staging fájl: {path}")

    properties = pd.read_csv(paths["property"])
    stations = pd.read_csv(paths["station"], dtype={"station_id": str})
    measurements = pd.read_csv(paths["measurement"], dtype={"station_id": str})
    green = pd.read_csv(paths["green"])
    for column in ("district_name", "property_type", "condition", "transaction_type"):
        properties[column] = properties[column].astype(str).str.strip()
    properties["transaction_type"] = properties["transaction_type"].str.lower()
    properties["listed_date"] = pd.to_datetime(properties["listed_date"], errors="coerce").dt.date
    for column in ("district_id", "room_count", "area_sqm", "price_huf", "price_per_sqm", "latitude", "longitude"):
        properties[column] = pd.to_numeric(properties[column], errors="coerce")
    properties = properties.drop_duplicates("listing_id", keep="last").reset_index(drop=True)
    assert_quality(
        validate_properties(properties), settings.quality_dir / "transform_properties.json", "transform_properties"
    )

    measurements["measured_at"] = pd.to_datetime(measurements["measured_at"], errors="coerce", utc=True)
    measurements["measurement_date"] = measurements["measured_at"].dt.date
    measurements["value"] = pd.to_numeric(measurements["value"], errors="coerce")
    measurements["pollutant"] = measurements["pollutant"].astype(str).str.lower().str.replace(".", "", regex=False)
    measurements["is_demo"] = _as_bool(measurements["is_demo"])
    measurements["is_modelled"] = _as_bool(measurements["is_modelled"])
    assert_quality(
        validate_environment(measurements), settings.quality_dir / "transform_environment.json", "transform_environment"
    )
    assert_quality(validate_stations(stations), settings.quality_dir / "transform_stations.json", "transform_stations")
    assert_quality(validate_green_space(green), settings.quality_dir / "transform_green.json", "transform_green")

    result = _nearest_station(properties, stations)
    fallback_any = pd.Series(False, index=result.index)
    unavailable_any = pd.Series(False, index=result.index)
    for pollutant in POLLUTANTS:
        assigned = _pollutant_assignment(result, stations, measurements, pollutant)
        result = result.join(assigned)
        fallback_any |= assigned[f"{pollutant}_value_origin"].eq("station_period_average")
        if pollutant != "o3":
            unavailable_any |= assigned[f"{pollutant}_value_origin"].eq("unavailable_in_network")
    result["used_period_fallback"] = fallback_any
    result["assignment_method"] = "per-pollutant nearest measuring station (Haversine); same-day value"
    result.loc[fallback_any, "assignment_method"] = (
        "per-pollutant nearest measuring station (Haversine); station period average"
    )
    result.loc[unavailable_any, "assignment_method"] += "; some pollutant missing in network"

    source_by_station = measurements.groupby("station_id")["source_name"].first()
    result["environment_source_name"] = (
        result["station_id"].map(source_by_station).fillna(measurements["source_name"].iloc[0])
    )
    result["environment_is_demo"] = bool(measurements["is_demo"].any())
    result["environment_is_modelled"] = bool(measurements["is_modelled"].any())

    green_columns = ["district_id", "green_space_share_pct", "source_name", "is_demo", "is_modelled"]
    green_join = green[green_columns].rename(
        columns={"source_name": "green_source_name", "is_demo": "green_is_demo", "is_modelled": "green_is_modelled"}
    )
    result = result.merge(green_join, on="district_id", how="left", validate="many_to_one")
    if result["green_space_share_pct"].isna().any():
        raise ValueError("A zöldfelületi staging nem fed le minden ingatlan-kerületet.")
    result = _attach_green_points(result, settings.staging_dir / "green_points.csv")
    point_coverage = float(result["green_share_500m_pct"].notna().mean())
    if (settings.staging_dir / "green_points.csv").exists() and point_coverage < 0.99:
        raise ValueError(f"A pontszintű zöldfelület csak a hirdetések {point_coverage:.0%}-át fedi le.")

    result["property_is_demo"] = _as_bool(result["is_demo"])
    result["property_is_modelled"] = _as_bool(result["is_modelled"])
    for column in ("environment_is_demo", "environment_is_modelled", "green_is_demo", "green_is_modelled"):
        result[column] = _as_bool(result[column])
    result["air_quality_category"] = result.apply(educational_air_category, axis=1)
    result["transformed_at"] = utc_now_iso()

    output = settings.curated_dir / "property_environment.csv"
    result.to_csv(output, index=False)
    write_json(
        settings.curated_dir / "property_environment.metadata.json",
        {
            "job": "transform_clean_spatial_join",
            "inputs": [str(path) for path in paths.values()],
            "output": str(output),
            "rows": int(len(result)),
            "districts": int(result["district_id"].nunique()),
            "join": "per-pollutant nearest measuring station (Haversine) + 3-NN IDW sensitivity",
            "green_join": "district share + listing point share within 300/500 m (OSM raster)",
            "green_point_coverage": point_coverage,
            "nearest_station_counts": {
                pollutant: result[f"{pollutant}_station_id"].value_counts().to_dict()
                for pollutant in POLLUTANTS
                if result[f"{pollutant}_station_id"].notna().any()
            },
            "completed_at": utc_now_iso(),
        },
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Tisztítás és térbeli összekapcsolás")
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args()
    print(run(Settings.from_env(args.root)))


if __name__ == "__main__":
    main()
