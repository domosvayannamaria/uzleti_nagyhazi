# ZöldOtthon BI

BI-rendszer Budapest XIX. (Kispest) és XX. (Pesterzsébet) kerületének lakáshirdetési árairól, levegőminőségéről és zöldfelületéről. Valós adatokon fut:

- ingatlan.com hirdetések (Apify), utcaszintű Nominatim-geokóddal;
- HungaroMet OLM 2024 éves átlagok, vagy élő OpenAQ v3;
- OpenStreetMap zöldfelület, 300/500 m-es pontmutatókkal.

Az adattárház DuckDB csillagséma, Redis KPI-cache-sel, Streamlit + Plotly dashboarddal és automatikusan számolt statisztikai következtetésekkel.


## Gyors indítás

Python 3.11+ szükséges.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -e ".[dev]"
ketkerulet all                    # teljes pipeline valós adatokon
streamlit run src/greenestate/dashboard.py
```

Docker: `docker compose up --build`. Ez elindítja a Redist, a pipeline-t (egyszer lefut) és a dashboardot a http://localhost:8501 címen. A `data/` mappa be van csatolva, így az eredmények helyben is láthatók.

## Élő OpenAQ (opcionális)

1. Regisztrálj ingyenesen itt: https://explore.openaq.org/register, majd a fiókoldalon másold ki az **API Key**-t.
2. Másold le a `.env.example` fájlt `.env` néven, és töltsd ki: `OPENAQ_API_KEY=<kulcs>`. A `.env` nem kerül gitbe.
3. Futtasd: `ketkerulet all --live-openaq`, vagy állíts be `OPENAQ_LIVE=true`-t, és futtasd a `ketkerulet all`-t / `docker compose up`-ot.

Élő módban a rendszer a budapesti állomások szenzoronkénti napi átlagait kéri le az utolsó `--days` (alapértelmezés: 365) napra. Ha a kulcs hiányzik vagy hibás, a futás egyértelmű hibával megáll, és nem tér át csendben más forrásra.

## Parancsok

| Parancs | Feladat |
|---|---|
| `ketkerulet extract-real-estate [--source PATH] [--demo]` | J1: Apify JSON → normalizálás, kizárás okkal, geokód |
| `ketkerulet extract-openaq [--live] [--days N] [--fallback PATH] [--green-source PATH] [--demo]` | J2: levegő + zöld |
| `ketkerulet transform` | J3: szennyezőnkénti legközelebbi állomás, IDW, zöld pontmutatók |
| `ketkerulet load` | J4: DuckDB csillagséma |
| `ketkerulet cache` | J5: Redis / JSON KPI-cache |
| `ketkerulet analyze` | J6: bootstrap, hedonikus OLS, Spearman → `data/curated/insights.{json,md}` |
| `ketkerulet all [--live-openaq] [--demo]` | mind egymás után |
| `ketkerulet status` | utolsó futások állapota |

A `make pipeline | pipeline-live | demo | dashboard | test | lint` célok ugyanezeket hívják.

## Adatok

| Útvonal | Tartalom |
|---|---|
| `data/input/apify/*.json` | 4 Apify-export (762 hirdetés, 2026-11-28/29) |
| `data/input/geocode_cache.csv` | 249 utca/cím Nominatim-koordinátája |
| `data/input/air_olm_2024.json` | 11 OLM-állomás, 30 éves átlag, lefedettséggel |
| `data/input/green_space.csv`, `green_points.csv` | OSM-zöld kerületi arány; 233 pont 300/500 m zöldje és park-távolsága |
| `data/demo/` | determinisztikus szintetikus demo (`--demo`) |
| `data/raw`, `staging`, `curated`, `quality`, `cache`, `warehouse.duckdb` | generált rétegek (nincsenek gitben) |

A kizárt hirdetések okkal együtt a `data/quality/excluded_listings.csv` fájlba kerülnek. Minden minőségi kapu JSON-riportot ír a `data/quality/` mappába.

## Tesztek

```bash
pytest
ruff check src tests
```

## Források és licencek

- Hirdetések: © ingatlan.com. Gyűjtés az Apify `studio-amba/ingatlan-scraper` actorral, oktatási célra, újraközlés nélkül.
- Geokódolás, zöldfelület, alaptérkép: © OpenStreetMap contributors, ODbL. A Nominatimot a használati szabályzatának megfelelően, gyorsítótárazva használtam.
- Levegő: HungaroMet Nonprofit Zrt., „A 2024. évi automata mérőhálózati adatok értékelése”, https://legszennyezettseg.met.hu ; illetve OpenAQ v3, https://docs.openaq.org .
