"""ZöldOtthon BI dashboard (Streamlit + Plotly).

Négy fül: Összefoglaló, Ár és környezet, Térkép és lefúrás, Adatút és minőség.
Az adatokat a DuckDB vw_property_environment nézetéből olvassa, a kerületi
KPI-kat pedig a Redis- vagy JSON-cache-ből, ha az friss.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import plotly.express as px
import streamlit as st

from greenestate.config import Settings
from greenestate.jobs.cache import read_cache

POLLUTANT_LABELS = {
    "pm25": "PM2.5 (µg/m³)",
    "pm10": "PM10 (µg/m³)",
    "no2": "NO₂ (µg/m³)",
    "o3": "O₃ (µg/m³)",
}
TRANSACTION_LABELS = {"sale": "Eladó lakások", "rent": "Kiadó lakások (havi díj)"}
DISTRICT_COLORS = {"XIX. kerület": "#2a9d8f", "XX. kerület": "#e76f51"}
ROOM_ORDER = ["1", "2", "3+", "ismeretlen"]
CONDITION_ORDER = [
    "új építésű",
    "újszerű",
    "felújított",
    "jó állapotú",
    "közepes állapotú",
    "felújítandó",
    "befejezetlen",
    "nincs megadva",
]
# Éves határértékek (µg/m³): EU 2008/50/EK irányelv és WHO 2021-es ajánlás.e.
LIMITS = {"no2": (40, 10), "pm10": (40, 15), "pm25": (25, 5)}
SOURCES_FOOTNOTE = (
    "Források: hirdetések – ingatlan.com, Apify studio-amba/ingatlan-scraper (2026-11-28/29); "
    "geokódolás – OpenStreetMap Nominatim; levegő – HungaroMet OLM 2024. évi automata értékelés "
    "(vagy élő OpenAQ v3); zöldfelület – OpenStreetMap (ODbL), 10 m-es raszter."
)


@st.cache_data(ttl=60)
def load_data(db_path: str) -> pd.DataFrame:
    with duckdb.connect(db_path, read_only=True) as connection:
        return connection.execute("SELECT * FROM vw_property_environment").fetchdf()


def read_json(path: Path) -> dict[str, object]:
    if not path.exists():
        return {"status": "hiányzik", "path": str(path)}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"status": "hibás JSON", "path": str(path), "error": str(exc)}


def price_unit(transaction_type: str) -> str:
    return "Ft/m²" if transaction_type == "sale" else "Ft/m²/hó"


def district_aggregation(frame: pd.DataFrame, pollutant: str) -> pd.DataFrame:
    """Kerületenkénti összesítés a pontdiagramokhoz és a korrelációhoz."""
    return frame.groupby(["district_id", "district_name"], as_index=False).agg(
        avg_price_per_sqm=("price_per_sqm", "mean"),
        avg_pollutant=(pollutant, "mean"),
        green_space_share_pct=("green_space_share_pct", "first"),
        listing_count=("listing_id", "count"),
        latitude=("district_latitude", "first"),
        longitude=("district_longitude", "first"),
        avg_station_distance_km=("station_distance_km", "mean"),
        fallback_share=("used_period_fallback", "mean"),
    )


def correlation_summary(aggregation: pd.DataFrame, x_column: str) -> tuple[float | None, int]:
    complete = aggregation[[x_column, "avg_price_per_sqm"]].dropna()
    if len(complete) < 3 or complete[x_column].nunique() < 2:
        return None, len(complete)
    return float(complete[x_column].corr(complete["avg_price_per_sqm"])), len(complete)


def _format_correlation(value: float | None, n: int) -> str:
    if n == 2:
        return "Pearson-r nem közölhető: két kerületi pontból a korreláció nem értelmezhető."
    return f"r = {value:.3f}; n = {n} kerület" if value is not None else f"r = nem számítható; n = {n} kerület"


def district_difference(aggregation: pd.DataFrame, column: str, unit: str) -> str:
    """Szövegesen leírja a XIX. és XX. kerület közötti különbséget."""
    complete = aggregation[["district_id", "district_name", column]].dropna().sort_values("district_id")
    if len(complete) != 2 or set(complete["district_id"]) != {19, 20}:
        return "A XIX–XX. kerületi különbséghez mindkét kerület adata szükséges."
    nineteenth, twentieth = complete.iloc[0], complete.iloc[1]
    difference = float(twentieth[column] - nineteenth[column])
    direction = "magasabb" if difference > 0 else "alacsonyabb" if difference < 0 else "azonos"
    magnitude = f"{abs(difference):,.1f}".replace(",", " ")
    return f"XX. kerület a XIX. kerülethez képest {magnitude} {unit} értékkel {direction}."


def fmt(value: float, digits: int = 0) -> str:
    if value is None or pd.isna(value):
        return "–"
    return f"{value:,.{digits}f}".replace(",", " ")


def _sidebar_filters(data: pd.DataFrame) -> tuple[pd.DataFrame, str, str]:
    with st.sidebar:
        st.header("Szűrők")
        available = [item for item in ("sale", "rent") if item in set(data["transaction_type"])]
        transaction_type = st.radio(
            "Hirdetés típusa", available, format_func=lambda item: TRANSACTION_LABELS[item], horizontal=False
        )
        part = data[data["transaction_type"] == transaction_type]
        districts = st.multiselect(
            "Kerület", sorted(part["district_name"].unique()), sorted(part["district_name"].unique())
        )
        date_min, date_max = part["listed_date"].min().date(), part["listed_date"].max().date()
        period = st.date_input(
            "Időszak (lekérés dátuma)", value=(date_min, date_max), min_value=date_min, max_value=date_max
        )
        property_types = st.multiselect(
            "Ingatlantípus", sorted(part["property_type"].unique()), sorted(part["property_type"].unique())
        )
        room_values = [item for item in ROOM_ORDER if item in set(part["room_category"].dropna())]
        rooms = st.multiselect(
            "Szobaszám", room_values, room_values, help="Félszoba egész szobának számít (ingatlan.com)."
        )
        condition_values = [item for item in CONDITION_ORDER if item in set(part["condition"])] + sorted(
            set(part["condition"]) - set(CONDITION_ORDER)
        )
        conditions = st.multiselect("Állapot", condition_values, condition_values)
        area_min, area_max = float(part["area_sqm"].min()), float(part["area_sqm"].max())
        area = st.slider("Alapterület (m²)", area_min, area_max, (area_min, area_max), step=1.0)
        exact_only = st.checkbox("Csak házszám/utca pontosságú hely", value=False)
        pollutant = st.selectbox(
            "Szennyezőanyag", ["no2", "pm10", "pm25"], format_func=lambda item: POLLUTANT_LABELS[item]
        )
    mask = (
        part["district_name"].isin(districts)
        & part["property_type"].isin(property_types)
        & part["room_category"].isin(rooms)
        & part["condition"].isin(conditions)
        & part["area_sqm"].between(*area)
    )
    if exact_only:
        mask &= part["geocode_level"].eq("exact")
    filtered = part[mask]
    if isinstance(period, (tuple, list)) and len(period) == 2:
        filtered = filtered[filtered["listed_date"].dt.date.between(*period)]
    return filtered, transaction_type, pollutant


def _district_kpis(frame: pd.DataFrame, pollutant: str) -> pd.DataFrame:
    return (
        frame.groupby("district_name")
        .agg(
            hirdetesek=("listing_id", "count"),
            median_nm_ar=("price_per_sqm", "median"),
            median_ar=("price_huf", "median"),
            median_terulet=("area_sqm", "median"),
            uj_epitesu_arany=("is_new_build", "mean"),
            zold_500m=("green_share_500m_pct", "mean"),
            park_tav=("nearest_park_forest_m", "median"),
            szennyezo=(pollutant, "mean"),
            kerulet_zold=("green_space_share_pct", "first"),
        )
        .reset_index()
    )


def _render_summary(filtered: pd.DataFrame, transaction_type: str, pollutant: str, insights: dict) -> None:
    unit = price_unit(transaction_type)
    kpis = _district_kpis(filtered, pollutant)
    columns = st.columns(len(kpis) or 1)
    for column, (_, row) in zip(columns, kpis.iterrows(), strict=False):
        with column:
            st.subheader(row["district_name"])
            a, b, c = st.columns(3)
            a.metric(f"Medián {unit}", fmt(row["median_nm_ar"]))
            b.metric(
                "Medián ár (Ft)", fmt(row["median_ar"] / 1e6, 1) + (" M" if transaction_type == "sale" else " M/hó")
            )
            c.metric("Hirdetések", fmt(row["hirdetesek"]))
            d, e, f = st.columns(3)
            d.metric("Zöld 500 m-en belül", f"{fmt(row['zold_500m'], 1)}%")
            e.metric("Kerületi zöld (OSM)", f"{fmt(row['kerulet_zold'], 1)}%")
            f.metric(POLLUTANT_LABELS[pollutant], fmt(row["szennyezo"], 1))
    left, right = st.columns(2)
    box = px.box(
        filtered,
        x="district_name",
        y="price_per_sqm",
        color="district_name",
        color_discrete_map=DISTRICT_COLORS,
        points="outliers",
        labels={"price_per_sqm": unit, "district_name": "Kerület"},
        title="Négyzetméterár-eloszlás kerületenként",
    )
    left.plotly_chart(box, width="stretch")
    rooms = filtered.groupby(["district_name", "room_category"], as_index=False)["price_per_sqm"].median()
    bar = px.bar(
        rooms,
        x="room_category",
        y="price_per_sqm",
        color="district_name",
        barmode="group",
        category_orders={"room_category": ROOM_ORDER},
        color_discrete_map=DISTRICT_COLORS,
        labels={"room_category": "Szobaszám", "price_per_sqm": f"Medián {unit}", "district_name": "Kerület"},
        title="Medián négyzetméterár szobaszám szerint",
    )
    right.plotly_chart(bar, width="stretch")
    st.subheader("Következtetések (teljes, szűretlen mintán számolva)")
    findings = insights.get("findings") or []
    if findings:
        for item in findings:
            st.markdown(f"- {item}")
    else:
        st.info("Az elemzés még nem futott, vagy demo módban vagyunk: `ketkerulet analyze`.")


def _render_environment(filtered: pd.DataFrame, transaction_type: str, pollutant: str, insights: dict) -> None:
    unit = price_unit(transaction_type)
    left, right = st.columns(2)
    scatter = px.scatter(
        filtered,
        x="green_share_500m_pct",
        y="price_per_sqm",
        color="district_name",
        color_discrete_map=DISTRICT_COLORS,
        hover_data=["street", "area_sqm", "condition", "nearest_park_forest_m"],
        opacity=0.65,
        labels={
            "green_share_500m_pct": "Zöldfelület aránya 500 m-es körzetben (%)",
            "price_per_sqm": unit,
            "district_name": "Kerület",
        },
        title="Hirdetésszintű ár és közeli zöldfelület",
    )
    left.plotly_chart(scatter, width="stretch")
    bins = filtered.assign(
        zold_sav=pd.cut(
            filtered["green_share_500m_pct"],
            [-0.1, 2, 5, 10, 20, 100],
            labels=["0–2%", "2–5%", "5–10%", "10–20%", "20%+"],
        )
    )
    banded = bins.groupby(["zold_sav", "district_name"], as_index=False, observed=True).agg(
        median=("price_per_sqm", "median"), n=("listing_id", "count")
    )
    right.plotly_chart(
        px.bar(
            banded,
            x="zold_sav",
            y="median",
            color="district_name",
            barmode="group",
            text="n",
            color_discrete_map=DISTRICT_COLORS,
            labels={"zold_sav": "Zöld 500 m-en belül", "median": f"Medián {unit}", "district_name": "Kerület"},
            title="Medián ár zöldfelületi sávonként (oszlopon: elemszám)",
        ),
        width="stretch",
    )
    left, right = st.columns(2)
    condition_frame = filtered.groupby(["condition", "district_name"], as_index=False).agg(
        median=("price_per_sqm", "median"), n=("listing_id", "count")
    )
    left.plotly_chart(
        px.bar(
            condition_frame,
            x="condition",
            y="median",
            color="district_name",
            barmode="group",
            text="n",
            category_orders={"condition": CONDITION_ORDER},
            color_discrete_map=DISTRICT_COLORS,
            labels={"condition": "Állapot", "median": f"Medián {unit}", "district_name": "Kerület"},
            title="Állapot szerinti medián ár",
        ),
        width="stretch",
    )
    air = (
        filtered.groupby("district_name")[["no2", "pm10", "pm25"]]
        .mean()
        .reset_index()
        .melt(id_vars="district_name", var_name="pollutant", value_name="value")
    )
    air["pollutant_label"] = air["pollutant"].map(POLLUTANT_LABELS)
    figure = px.bar(
        air,
        x="pollutant_label",
        y="value",
        color="district_name",
        barmode="group",
        color_discrete_map=DISTRICT_COLORS,
        labels={"pollutant_label": "", "value": "Éves átlag (µg/m³)", "district_name": "Kerület"},
        title="Hozzárendelt levegőterhelés vs. WHO 2021 ajánlás (szaggatott)",
    )
    for index, key in enumerate(("no2", "pm10", "pm25")):
        figure.add_shape(
            type="line",
            x0=index - 0.45,
            x1=index + 0.45,
            y0=LIMITS[key][1],
            y1=LIMITS[key][1],
            line={"dash": "dash", "color": "#555"},
        )
    right.plotly_chart(figure, width="stretch")
    model = insights.get("hedonic_sale_model")
    if model:
        st.subheader(f"Hedonikus árm modell – eladó lakások (n = {model['n']}, R² = {model['r2']:.2f})")
        terms = pd.DataFrame(model["terms"])
        terms = terms[terms["term"] != "const"]
        forest = px.scatter(
            terms,
            x="effect_pct",
            y="term",
            error_x=terms["effect_ci_high_pct"] - terms["effect_pct"],
            error_x_minus=terms["effect_pct"] - terms["effect_ci_low_pct"],
            labels={"effect_pct": "Hatás a négyzetméterárra (%), 95% CI", "term": ""},
        )
        forest.add_vline(x=0, line_dash="dot")
        st.plotly_chart(forest, width="stretch")
        st.caption(
            "log(Ft/m²) OLS, HC1 robusztus hibákkal. Referencia: XIX. kerület, „jó állapotú”, nem földszint. "
            "Asszociációs (nem oksági) becslés hirdetési (kínálati) árakon."
        )
    station_columns = [f"{pollutant}_station_id", f"{pollutant}_station_distance_km", pollutant, f"{pollutant}_idw"]
    stations = filtered.groupby(["district_name", station_columns[0]], as_index=False).agg(
        hirdetesek=("listing_id", "count"),
        atlag_tav_km=(station_columns[1], "mean"),
        ertek=(station_columns[2], "mean"),
        idw=(station_columns[3], "mean"),
    )
    st.markdown(f"**{POLLUTANT_LABELS[pollutant]} – hozzárendelt mérőállomások**")
    st.dataframe(stations.round(2), width="stretch", hide_index=True)


def _render_map(filtered: pd.DataFrame, stations: pd.DataFrame, transaction_type: str, pollutant: str) -> None:
    unit = price_unit(transaction_type)
    points = filtered.copy()
    points["kind"] = "hirdetés"
    figure = px.scatter_map(
        points,
        lat="latitude",
        lon="longitude",
        color="price_per_sqm",
        size="area_sqm",
        size_max=14,
        color_continuous_scale="Viridis",
        hover_name="street",
        hover_data={
            "price_per_sqm": ":,.0f",
            "price_huf": ":,.0f",
            "condition": True,
            "green_share_500m_pct": True,
            "latitude": False,
            "longitude": False,
        },
        labels={"price_per_sqm": unit, "green_share_500m_pct": "Zöld 500 m (%)"},
        zoom=12.2,
        center={"lat": 47.442, "lon": 19.128},
        height=560,
    )
    if not stations.empty:
        figure.add_scattermap(
            lat=stations["latitude"],
            lon=stations["longitude"],
            mode="markers+text",
            marker={"size": 14, "color": "#d62828"},
            text=stations["station_name"].str.replace("Budapest ", ""),
            textposition="top right",
            name="OLM mérőállomás",
        )
    figure.update_layout(map_style="open-street-map", margin={"l": 0, "r": 0, "t": 10, "b": 0})
    st.plotly_chart(figure, width="stretch")
    st.caption(
        "Pontok: utca/házszám szintű Nominatim-geokód (azonos utcán lévő hirdetések egy pontba esnek); "
        "a 4 nem geokódolható városrész-megjelölés a kerület centroidján. Alaptérkép © OpenStreetMap contributors."
    )
    st.divider()
    st.subheader("Lefúrás: kerület → utca → hirdetés")
    district = st.selectbox("Kerület", sorted(filtered["district_name"].unique()))
    detail = filtered[filtered["district_name"] == district]
    streets = (
        detail.groupby("street", as_index=False)
        .agg(
            hirdetesek=("listing_id", "count"),
            median_nm_ar=("price_per_sqm", "median"),
            zold_500m=("green_share_500m_pct", "first"),
            park_tav_m=("nearest_park_forest_m", "first"),
            szennyezo=(pollutant, "mean"),
        )
        .sort_values("hirdetesek", ascending=False)
    )
    st.dataframe(streets.round(1), width="stretch", hide_index=True)
    street = st.selectbox("Utca / városrész", ["(összes)"] + streets["street"].tolist())
    if street != "(összes)":
        detail = detail[detail["street"] == street]
    columns = [
        "listing_id",
        "listed_date",
        "street",
        "room_category",
        "condition",
        "area_sqm",
        "price_huf",
        "price_per_sqm",
        "floor_number",
        "green_share_500m_pct",
        "nearest_park_forest_m",
        "no2",
        "pm10",
        "pm25",
        f"{pollutant}_station_id",
        f"{pollutant}_station_distance_km",
        "geocode_level",
        "url",
    ]
    st.dataframe(
        detail[[column for column in columns if column in detail]].sort_values("price_per_sqm", ascending=False),
        width="stretch",
        hide_index=True,
        column_config={"url": st.column_config.LinkColumn("Hirdetés")},
    )


def _render_lineage(settings: Settings, filtered: pd.DataFrame, transaction_type: str) -> None:
    cache_records, cache_status = read_cache(settings)
    st.subheader("KPI-cache (Redis → JSON fallback)")
    st.json(cache_status)
    cached = pd.DataFrame(cache_records)
    if not cached.empty:
        st.dataframe(cached[cached["transaction_type"] == transaction_type], width="stretch", hide_index=True)
    st.subheader("Kiszűrt hirdetések (indoklással)")
    excluded_path = settings.quality_dir / "excluded_listings.csv"
    if excluded_path.exists():
        excluded = pd.read_csv(excluded_path)
        st.dataframe(
            excluded[["listing_id", "district_name", "transaction_type", "area_sqm", "price_huf", "exclusion_reason"]],
            width="stretch",
            hide_index=True,
        )
    st.subheader("Hozzárendelési módszer és eredet")
    st.dataframe(
        filtered[["geocode_level", "assignment_method", "environment_source_name"]]
        .value_counts()
        .rename("sorok")
        .reset_index(),
        width="stretch",
        hide_index=True,
    )
    st.subheader("Pipeline állapot, raw manifest, adatminőségi riportok")
    st.json(read_json(settings.data_dir / "pipeline_status.json"), expanded=False)
    st.json(read_json(settings.raw_dir / "manifest.json"), expanded=False)
    reports: dict[str, Any] = {path.stem: read_json(path) for path in sorted(settings.quality_dir.glob("*.json"))}
    failed = {
        name: report for name, report in reports.items() if isinstance(report, dict) and not report.get("passed", True)
    }
    if failed:
        st.error(failed)
    else:
        st.success(f"{len(reports)} / {len(reports)} minőségi riport sikeres.")
    st.json(reports, expanded=False)
    st.code(
        "Apify JSON + Nominatim geokód │ HungaroMet OLM / OpenAQ │ OSM zöldfelület\n"
        "   → data/raw (SHA-256 manifest) → staging (+ minőségi kapuk) → térbeli join (per-szennyező legközelebbi\n"
        "   állomás, IDW, 300/500 m zöld) → DuckDB csillagséma → Redis/JSON KPI-cache → elemzés → Streamlit"
    )


def render_dashboard(settings: Settings | None = None) -> None:
    settings = settings or Settings.from_env()
    st.set_page_config(page_title="ZöldOtthon BI", page_icon="🌿", layout="wide")
    st.title("ZöldOtthon BI – Kispest (XIX.) és Pesterzsébet (XX.)")
    st.caption("Lakáshirdetési árak, levegőminőség és zöldfelület egy nézetben")
    if not settings.db_path.exists():
        st.error("Az adattárház még nem készült el. Futtasd: `ketkerulet all`")
        st.stop()
    data = load_data(str(settings.db_path))
    data["listed_date"] = pd.to_datetime(data["listed_date"])
    data["is_new_build"] = data["is_new_build"].fillna(False).astype(bool)
    if data[["property_is_demo", "environment_is_demo", "green_is_demo"]].any(axis=None):
        st.warning("⚠️ DEMO mód: szintetikus adatok – az eredmények nem valós következtetések.")
    filtered, transaction_type, pollutant = _sidebar_filters(data)
    if filtered.empty:
        st.warning("A szűrők mellett nincs megjeleníthető adat.")
        st.stop()
    insights = read_json(settings.curated_dir / "insights.json")
    stations_path = settings.staging_dir / "stations.csv"
    stations = pd.read_csv(stations_path) if stations_path.exists() else pd.DataFrame()
    st.caption(f"Szűrt hirdetések: {len(filtered)} / {int((data['transaction_type'] == transaction_type).sum())}")
    summary, environment, map_tab, lineage = st.tabs(
        ["📊 Összefoglaló", "🌳 Ár és környezet", "🗺️ Térkép és lefúrás", "🔎 Adatút és minőség"]
    )
    with summary:
        _render_summary(filtered, transaction_type, pollutant, insights)
    with environment:
        _render_environment(filtered, transaction_type, pollutant, insights)
    with map_tab:
        _render_map(filtered, stations, transaction_type, pollutant)
    with lineage:
        _render_lineage(settings, filtered, transaction_type)
    st.caption(SOURCES_FOOTNOTE)


if __name__ == "__main__":
    render_dashboard()
