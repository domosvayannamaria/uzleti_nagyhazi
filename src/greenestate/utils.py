"""Közös segédfüggvények: fájlkezelés, metaadatok és távolságszámítás."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def write_json(path: Path, payload: Any) -> None:
    """JSON-fájl biztonságos felülírása: előbb ideiglenes fájlba ír, aztán kicseréli."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot_file(source: Path, destination: Path) -> dict[str, Any]:
    """Forrásfájl másolása a raw rétegbe; visszaadja a manifesthez a méretet és a SHA-256 hash-t."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return {
        "file": destination.name,
        "sha256": sha256_file(destination),
        "bytes": destination.stat().st_size,
        "captured_at": utc_now_iso(),
    }


def update_manifest(raw_dir: Path, entry_name: str, metadata: dict[str, Any]) -> Path:
    path = raw_dir / "manifest.json"
    payload: dict[str, Any] = {"manifest_version": 1, "snapshots": {}}
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    payload.setdefault("snapshots", {})[entry_name] = metadata
    payload["updated_at"] = utc_now_iso()
    write_json(path, payload)
    return path


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Két WGS84-pont távolsága kilométerben (Haversine-képlet)."""
    radius_km = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius_km * math.asin(math.sqrt(a))
