"""Beállítások beolvasása környezeti változókból (.env)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Futási útvonalak és a külső szolgáltatások beállításai."""

    root: Path
    data_dir: Path
    db_path: Path
    redis_url: str | None
    openaq_api_key: str | None
    openaq_live: bool
    cache_ttl_seconds: int

    @classmethod
    def from_env(cls, root: Path | None = None) -> Settings:
        project_root = (root or PROJECT_ROOT).resolve()
        load_dotenv(project_root / ".env")
        data_dir = Path(os.getenv("GREENESTATE_DATA_DIR", project_root / "data"))
        db_path = Path(os.getenv("GREENESTATE_DB_PATH", data_dir / "warehouse.duckdb"))
        return cls(
            root=project_root,
            data_dir=data_dir,
            db_path=db_path,
            redis_url=os.getenv("REDIS_URL") or None,
            openaq_api_key=os.getenv("OPENAQ_API_KEY") or None,
            openaq_live=os.getenv("OPENAQ_LIVE", "false").lower() in {"1", "true", "yes"},
            cache_ttl_seconds=int(os.getenv("GREENESTATE_CACHE_TTL_SECONDS", "3600")),
        )

    @property
    def input_dir(self) -> Path:
        return self.data_dir / "input"

    @property
    def demo_dir(self) -> Path:
        """A szintetikus demo-bemenetek mappája (csak a --demo módhoz és a tesztekhez)."""
        return self.data_dir / "demo"

    @property
    def apify_dir(self) -> Path:
        return self.input_dir / "apify"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / "staging"

    @property
    def curated_dir(self) -> Path:
        return self.data_dir / "curated"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def quality_dir(self) -> Path:
        return self.data_dir / "quality"

    def ensure_directories(self) -> None:
        for path in (
            self.input_dir,
            self.demo_dir,
            self.raw_dir,
            self.staging_dir,
            self.curated_dir,
            self.cache_dir,
            self.quality_dir,
            self.db_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)
