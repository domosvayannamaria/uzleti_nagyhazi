.PHONY: install pipeline pipeline-live demo test lint dashboard clean-data

install:
	python -m pip install -e ".[dev]"

# Valós adatok: Apify-hirdetések + HungaroMet OLM 2024 + OSM zöldfelület
pipeline:
	ketkerulet all

# Élő OpenAQ v3 (OPENAQ_API_KEY kell a .env-ben)
pipeline-live:
	ketkerulet all --live-openaq

# Szintetikus, determinisztikus demo-adatok
demo:
	ketkerulet all --demo

test:
	pytest

lint:
	ruff check src tests

dashboard:
	streamlit run src/greenestate/dashboard.py

clean-data:
	python -c "from pathlib import Path; import shutil; root=Path('data'); [shutil.rmtree(root / name, ignore_errors=True) for name in ('raw','staging','curated','cache','quality')]; [(root / name).unlink(missing_ok=True) for name in ('warehouse.duckdb','warehouse.metadata.json','pipeline_status.json')]"
