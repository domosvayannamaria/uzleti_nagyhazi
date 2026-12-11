"""Parancssori vezérlő: az ETL-jobok egyenkénti vagy együttes futtatása."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

from greenestate import analysis
from greenestate.config import Settings
from greenestate.demo import generate_demo_data
from greenestate.jobs import cache, extract_openaq, extract_real_estate, load, transform
from greenestate.utils import utc_now_iso, write_json

Job = Callable[[], object]


def _record_status(settings: Settings, job_name: str, status: str, detail: str | None = None) -> None:
    path = settings.data_dir / "pipeline_status.json"
    payload = {"pipeline": "ZöldOtthon BI", "jobs": {}}
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    payload.setdefault("jobs", {})[job_name] = {
        "status": status,
        "updated_at": utc_now_iso(),
        "detail": detail,
    }
    payload["updated_at"] = utc_now_iso()
    write_json(path, payload)


def _execute(settings: Settings, name: str, job: Job) -> object:
    _record_status(settings, name, "running")
    try:
        result = job()
    except Exception as exc:
        _record_status(settings, name, "failed", f"{type(exc).__name__}: {exc}")
        raise
    _record_status(settings, name, "completed", str(result))
    return result


def run_all(settings: Settings, live_openaq: bool = False, demo: bool = False) -> None:
    """Lefuttatja az összes ETL-jobot, majd az elemzést.

    Alapesetben valós adatokkal fut (Apify-hirdetések, HungaroMet OLM, OSM zöld).
    live_openaq=True esetén a levegőadat élőben jön az OpenAQ API-ból,
    demo=True esetén szintetikus tesztadatokkal fut.
    """
    settings.ensure_directories()
    write_json(
        settings.data_dir / "pipeline_status.json",
        {"pipeline": "ZöldOtthon BI", "mode": "demo" if demo else "real", "jobs": {}, "updated_at": utc_now_iso()},
    )
    if demo:
        _execute(settings, "generate_demo", lambda: generate_demo_data(settings))
    _execute(settings, "extract_real_estate", lambda: extract_real_estate.run(settings, demo=demo))
    _execute(settings, "extract_air_environment", lambda: extract_openaq.run(settings, live=live_openaq, demo=demo))
    _execute(settings, "transform", lambda: transform.run(settings))
    _execute(settings, "load", lambda: load.run(settings))
    _execute(settings, "cache", lambda: cache.run(settings))
    _execute(settings, "analyze", lambda: analysis.run(settings))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="KétKerület BI folyamatvezérlő")
    parser.add_argument("--root", type=Path, default=None, help="Projekt gyökérkönyvtár")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("generate-demo", help="Determinisztikus demo bemenet létrehozása")
    real_estate_parser = subparsers.add_parser("extract-real-estate", help="Ingatlanhirdetések kinyerése (Apify JSON)")
    real_estate_parser.add_argument("--source", type=Path, default=None, help="Apify JSON fájl vagy mappa")
    real_estate_parser.add_argument("--demo", action="store_true", help="Szintetikus demo CSV")
    openaq_parser = subparsers.add_parser("extract-openaq", help="Levegő- és zöldfelületi adatok kinyerése")
    openaq_parser.add_argument("--live", action="store_true", help="Élő OpenAQ v3 API (OPENAQ_API_KEY kell)")
    openaq_parser.add_argument("--days", type=int, default=365, help="Élő módban ennyi nap napi átlaga")
    openaq_parser.add_argument("--fallback", type=Path, default=None, help="Offline levegő JSON")
    openaq_parser.add_argument("--green-source", type=Path, default=None)
    openaq_parser.add_argument("--demo", action="store_true")
    subparsers.add_parser("transform", help="Tisztítás és térbeli összekapcsolás")
    subparsers.add_parser("load", help="DuckDB csillagséma betöltése")
    subparsers.add_parser("cache", help="Kerületi KPI-k gyorsítótárazása")
    subparsers.add_parser("analyze", help="Statisztikai következtetések (insights.json / .md)")
    all_parser = subparsers.add_parser("all", help="A teljes folyamat futtatása valós adatokon")
    all_parser.add_argument("--live-openaq", action="store_true", help="Élő OpenAQ v3 API")
    all_parser.add_argument("--demo", action="store_true", help="Szintetikus demo-adatokkal fut")
    subparsers.add_parser("status", help="Utolsó job-futások állapota")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    settings = Settings.from_env(args.root)
    settings.ensure_directories()
    if args.command == "generate-demo":
        result = _execute(settings, "generate_demo", lambda: generate_demo_data(settings))
    elif args.command == "extract-real-estate":
        result = _execute(
            settings, "extract_real_estate", lambda: extract_real_estate.run(settings, args.source, args.demo)
        )
    elif args.command == "extract-openaq":
        result = _execute(
            settings,
            "extract_air_environment",
            lambda: extract_openaq.run(
                settings,
                live=args.live or None,
                fallback=args.fallback,
                green_source=args.green_source,
                demo=args.demo,
                days=args.days,
            ),
        )
    elif args.command == "transform":
        result = _execute(settings, "transform", lambda: transform.run(settings))
    elif args.command == "load":
        result = _execute(settings, "load", lambda: load.run(settings))
    elif args.command == "cache":
        result = _execute(settings, "cache", lambda: cache.run(settings))
    elif args.command == "analyze":
        result = _execute(settings, "analyze", lambda: analysis.run(settings))
    elif args.command == "all":
        run_all(settings, live_openaq=args.live_openaq or settings.openaq_live, demo=args.demo)
        result = "A teljes pipeline sikeresen lefutott."
    else:
        status_path = settings.data_dir / "pipeline_status.json"
        result = status_path.read_text(encoding="utf-8") if status_path.exists() else "Még nincs futás."
    print(result)


if __name__ == "__main__":
    main()
