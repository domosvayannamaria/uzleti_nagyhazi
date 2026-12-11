"""5. job: a kerületi KPI-k mentése Redisbe, ha az nem elérhető, JSON-fájlba."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import duckdb
import redis

from greenestate.config import Settings
from greenestate.utils import sha256_file, utc_now_iso, write_json

CACHE_NAMESPACE = "ketkerulet"
CACHE_SCHEMA_VERSION = "v1"
KPI_SQL = """
SELECT
    district_id,
    district_name,
    transaction_type,
    count(*) AS listing_count,
    round(avg(price_per_sqm), 0) AS avg_price_per_sqm,
    round(median(price_per_sqm), 0) AS median_price_per_sqm,
    round(avg(pm25), 2) AS avg_pm25,
    round(avg(pm10), 2) AS avg_pm10,
    round(avg(no2), 2) AS avg_no2,
    round(avg(o3), 2) AS avg_o3,
    round(avg(green_space_share_pct), 2) AS green_space_share_pct,
    round(avg(green_share_500m_pct), 2) AS avg_green_share_500m_pct,
    round(median(nearest_park_forest_m), 0) AS median_park_distance_m,
    round(median(price_huf), 0) AS median_price_huf,
    round(median(area_sqm), 1) AS median_area_sqm,
    bool_or(used_period_fallback) AS contains_period_fallback,
    bool_or(property_is_demo OR environment_is_demo OR green_is_demo) AS contains_demo_data,
    bool_or(property_is_modelled OR environment_is_modelled OR green_is_modelled) AS contains_modelled_data
FROM vw_property_environment
GROUP BY district_id, district_name, transaction_type
ORDER BY district_id, transaction_type
"""


def _records(settings: Settings) -> list[dict[str, Any]]:
    if not settings.db_path.exists():
        raise FileNotFoundError(f"Hiányzó DuckDB: {settings.db_path}")
    with duckdb.connect(str(settings.db_path), read_only=True) as connection:
        cursor = connection.execute(KPI_SQL)
        columns = [item[0] for item in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _cache_version(settings: Settings) -> str:
    return sha256_file(settings.db_path)[:16]


def read_cache(settings: Settings) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Beolvassa a cache-t (Redis, különben JSON); csak akkor adja vissza, ha egyezik a DuckDB aktuális verziójával."""
    redis_error: str | None = None
    expected_version = _cache_version(settings) if settings.db_path.exists() else None
    if settings.redis_url:
        try:
            client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
            version = client.get(f"{CACHE_NAMESPACE}:{CACHE_SCHEMA_VERSION}:current")
            if version and version == expected_version:
                key = f"{CACHE_NAMESPACE}:{CACHE_SCHEMA_VERSION}:district_kpis:{version}"
                payload = client.get(key)
                if payload:
                    return json.loads(payload), {
                        "reader_backend": "redis",
                        "cache_version": version,
                        "ttl_seconds_remaining": client.ttl(key),
                        "redis_error": None,
                    }
        except (redis.RedisError, OSError, ValueError, json.JSONDecodeError) as exc:
            redis_error = f"{type(exc).__name__}: {exc}"
    path = settings.cache_dir / "district_kpis.json"
    if not path.exists():
        return [], {"reader_backend": "missing", "redis_error": redis_error}
    payload = json.loads(path.read_text(encoding="utf-8"))
    metadata = dict(payload.get("metadata", {}))
    if metadata.get("cache_version") != expected_version:
        metadata.update({"reader_backend": "stale_json", "redis_error": redis_error})
        return [], metadata
    metadata.update({"reader_backend": "local_json", "redis_error": redis_error or metadata.get("redis_error")})
    return payload.get("districts", []), metadata


def run(settings: Settings) -> Path:
    settings.ensure_directories()
    records = _records(settings)
    completed_at = utc_now_iso()
    version = _cache_version(settings)
    backend = "local_json"
    redis_error: str | None = None
    if settings.redis_url:
        try:
            client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
            client.ping()
            key = f"{CACHE_NAMESPACE}:{CACHE_SCHEMA_VERSION}:district_kpis:{version}"
            current_key = f"{CACHE_NAMESPACE}:{CACHE_SCHEMA_VERSION}:current"
            pipeline = client.pipeline(transaction=True)
            pipeline.set(key, json.dumps(records, ensure_ascii=False), ex=settings.cache_ttl_seconds)
            pipeline.set(current_key, version, ex=settings.cache_ttl_seconds)
            pipeline.execute()
            backend = "redis"
        except (redis.RedisError, OSError, ValueError) as exc:
            redis_error = f"{type(exc).__name__}: {exc}"

    output = settings.cache_dir / "district_kpis.json"
    write_json(
        output,
        {
            "metadata": {
                "schema_version": CACHE_SCHEMA_VERSION,
                "cache_version": version,
                "backend": backend,
                "redis_configured": bool(settings.redis_url),
                "redis_error": redis_error,
                "ttl_seconds": settings.cache_ttl_seconds,
                "completed_at": completed_at,
                "district_count": len({row["district_id"] for row in records}),
                "record_count": len(records),
                "source_of_truth": str(settings.db_path),
            },
            "districts": records,
        },
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Kerületi KPI-k gyorsítótárazása")
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args()
    print(run(Settings.from_env(args.root)))


if __name__ == "__main__":
    main()
