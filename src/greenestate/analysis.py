"""Statisztikai elemzés az összekapcsolt hirdetés–környezet táblán.

Kiszámolja a kerületi mediánokat és a XIX–XX különbség 95%-os bootstrap
konfidencia-intervallumát, az árakat állapot és szobaszám szerint, a bruttó
bérleti hozamot, egy hedonikus regressziót (log négyzetméterár, robusztus HC1
hibákkal) és a zöldfelület–ár Spearman-korrelációt kerületen belül.

Az eredmény a curated/insights.json és insights.md fájlba kerül,
ezt mutatja a dashboard „Következtetések” része.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from greenestate.config import Settings
from greenestate.utils import utc_now_iso, write_json

RNG_SEED = 20261129
BOOTSTRAP_ROUNDS = 4000
REFERENCE_CONDITION = "jó állapotú"
DISTRICT_LABEL = {19: "XIX. (Kispest)", 20: "XX. (Pesterzsébet)"}


def _bootstrap_median_diff(a: np.ndarray, b: np.ndarray, rounds: int = BOOTSTRAP_ROUNDS) -> tuple[float, float, float]:
    rng = np.random.default_rng(RNG_SEED)
    diffs = np.median(rng.choice(a, (rounds, len(a))), axis=1) - np.median(rng.choice(b, (rounds, len(b))), axis=1)
    return float(np.median(a) - np.median(b)), float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))


def _spearman(x: pd.Series, y: pd.Series) -> tuple[float, int]:
    frame = pd.DataFrame({"x": x, "y": y}).dropna()
    if len(frame) < 10:
        return float("nan"), len(frame)
    return float(frame["x"].rank().corr(frame["y"].rank())), len(frame)


def _ols_hc1(y: np.ndarray, x: pd.DataFrame) -> pd.DataFrame:
    """OLS regresszió heteroszkedaszticitásra robusztus (HC1) standard hibákkal."""
    design = np.column_stack([np.ones(len(x)), x.to_numpy(dtype=float)])
    names = ["const", *x.columns]
    beta, *_ = np.linalg.lstsq(design, y, rcond=None)
    residual = y - design @ beta
    n, k = design.shape
    xtx_inv = np.linalg.pinv(design.T @ design)
    meat = design.T @ (design * residual[:, None] ** 2)
    cov = xtx_inv @ meat @ xtx_inv * n / (n - k)
    se = np.sqrt(np.diag(cov))
    r2 = 1 - residual.var() / y.var()
    table = pd.DataFrame({"term": names, "coef": beta, "se": se})
    table["t"] = table["coef"] / table["se"]
    table["ci_low"] = table["coef"] - 1.96 * table["se"]
    table["ci_high"] = table["coef"] + 1.96 * table["se"]
    # Log-lineáris modell: az együtthatóból százalékos hatást számolunk.
    table["effect_pct"] = (np.exp(table["coef"]) - 1) * 100
    table["effect_ci_low_pct"] = (np.exp(table["ci_low"]) - 1) * 100
    table["effect_ci_high_pct"] = (np.exp(table["ci_high"]) - 1) * 100
    table.attrs.update({"n": int(n), "r2": float(r2), "adj_r2": float(1 - (1 - r2) * (n - 1) / (n - k))})
    return table


def hedonic_sale_model(frame: pd.DataFrame) -> pd.DataFrame:
    sale = frame[frame["transaction_type"].eq("sale")].copy()
    sale = sale.dropna(subset=["price_per_sqm", "area_sqm", "green_share_500m_pct", "nearest_park_forest_m"])
    x = pd.DataFrame(index=sale.index)
    x["XX_kerulet"] = sale["district_id"].eq(20).astype(float)
    x["log_alapterulet"] = np.log(sale["area_sqm"])
    for condition in sorted(sale["condition"].unique()):
        if condition == REFERENCE_CONDITION:
            continue
        if (sale["condition"] == condition).sum() >= 5:
            x[f"allapot: {condition}"] = sale["condition"].eq(condition).astype(float)
    floor = pd.to_numeric(sale.get("floor_number"), errors="coerce")
    x["foldszint"] = floor.le(0).fillna(False).astype(float)
    x["zold_500m_10pp"] = sale["green_share_500m_pct"] / 10.0
    x["park_tavolsag_100m"] = sale["nearest_park_forest_m"] / 100.0
    x["pontatlan_hely"] = sale["geocode_level"].ne("exact").astype(float)
    return _ols_hc1(np.log(sale["price_per_sqm"].to_numpy(dtype=float)), x)


def _fmt_huf(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ") + " Ft"


def compute_insights(frame: pd.DataFrame, station_names: dict[str, str] | None = None) -> dict[str, Any]:
    frame = frame.copy()
    frame["price_per_sqm"] = pd.to_numeric(frame["price_per_sqm"], errors="coerce")
    insights: dict[str, Any] = {"generated_at": utc_now_iso(), "rows": int(len(frame)), "findings": []}

    district_stats = []
    for (transaction, district), group in frame.groupby(["transaction_type", "district_id"]):
        district_stats.append(
            {
                "transaction_type": transaction,
                "district_id": int(district),
                "n": int(len(group)),
                "median_price_huf": float(group["price_huf"].median()),
                "median_price_per_sqm": float(group["price_per_sqm"].median()),
                "median_area_sqm": float(group["area_sqm"].median()),
                "share_new_build_pct": float(100 * group["is_new_build"].astype(str).eq("True").mean()),
                "mean_green_500m_pct": float(group["green_share_500m_pct"].mean()),
                "median_park_distance_m": float(group["nearest_park_forest_m"].median()),
                "mean_no2": float(group["no2"].mean()),
                "mean_pm10": float(group["pm10"].mean()),
                "mean_pm25": float(group["pm25"].mean()),
            }
        )
    insights["district_stats"] = district_stats
    stats = pd.DataFrame(district_stats).set_index(["transaction_type", "district_id"])

    differences = {}
    for transaction in ("sale", "rent"):
        a = frame.query("transaction_type == @transaction and district_id == 19")["price_per_sqm"].dropna().to_numpy()
        b = frame.query("transaction_type == @transaction and district_id == 20")["price_per_sqm"].dropna().to_numpy()
        if len(a) >= 10 and len(b) >= 10:
            diff, low, high = _bootstrap_median_diff(a, b)
            differences[transaction] = {
                "median_diff_xix_minus_xx": diff,
                "ci95": [low, high],
                "relative_pct": 100 * diff / float(np.median(b)),
                "significant": bool(low > 0 or high < 0),
            }
    insights["district_difference"] = differences

    condition_table = (
        frame[frame["transaction_type"].eq("sale")]
        .groupby("condition")["price_per_sqm"]
        .agg(["count", "median"])
        .sort_values("median", ascending=False)
    )
    insights["sale_condition_medians"] = condition_table.reset_index().to_dict("records")
    rooms_table = frame.groupby(["transaction_type", "room_category"])["price_per_sqm"].agg(["count", "median"])
    insights["room_category_medians"] = rooms_table.reset_index().to_dict("records")

    yields = {}
    for district in (19, 20):
        try:
            rent = stats.loc[("rent", district), "median_price_per_sqm"]
            sale = stats.loc[("sale", district), "median_price_per_sqm"]
        except KeyError:
            continue
        yields[district] = float(100 * rent * 12 / sale)
    insights["gross_rental_yield_pct"] = yields

    correlations = {}
    for district in (19, 20):
        part = frame[frame["transaction_type"].eq("sale") & frame["district_id"].eq(district)]
        rho_green, n_green = _spearman(part["green_share_500m_pct"], part["price_per_sqm"])
        rho_park, _ = _spearman(part["nearest_park_forest_m"], part["price_per_sqm"])
        correlations[district] = {
            "rho_green500_vs_ppsm": rho_green,
            "rho_park_distance_vs_ppsm": rho_park,
            "n": n_green,
        }
    insights["green_price_spearman"] = correlations

    model = hedonic_sale_model(frame)
    insights["hedonic_sale_model"] = {
        "n": model.attrs["n"],
        "r2": model.attrs["r2"],
        "adj_r2": model.attrs["adj_r2"],
        "reference_condition": REFERENCE_CONDITION,
        "terms": model.round(4).to_dict("records"),
    }

    station_counts = {
        pollutant: frame[f"{pollutant}_station_id"].value_counts().to_dict()
        for pollutant in ("pm25", "pm10", "no2")
        if f"{pollutant}_station_id" in frame
    }
    insights["air_station_assignment"] = station_counts

    # Szöveges megállapítások a dashboardhoz
    findings = insights["findings"]
    if "sale" in differences:
        d = differences["sale"]
        findings.append(
            "Eladó lakások: a XIX. kerület medián négyzetméterára "
            f"{_fmt_huf(stats.loc[('sale', 19), 'median_price_per_sqm'])}, a XX. kerületé "
            f"{_fmt_huf(stats.loc[('sale', 20), 'median_price_per_sqm'])}; a különbség "
            f"{d['relative_pct']:+.1f}% (95% bootstrap CI: {_fmt_huf(d['ci95'][0])} … {_fmt_huf(d['ci95'][1])}/m²)"
            + (" – statisztikailag kimutatható." if d["significant"] else " – nem szignifikáns.")
        )
    if "rent" in differences:
        d = differences["rent"]
        findings.append(
            "Kiadó lakások: medián bérleti díj/m² XIX: "
            f"{_fmt_huf(stats.loc[('rent', 19), 'median_price_per_sqm'])}, XX: "
            f"{_fmt_huf(stats.loc[('rent', 20), 'median_price_per_sqm'])} havonta; különbség {d['relative_pct']:+.1f}%"
            + (" (szignifikáns)." if d["significant"] else " (a 95% CI tartalmazza a nullát, nem szignifikáns).")
        )
    if yields:
        findings.append(
            "Bruttó bérleti hozam (medián bérleti díj/m² × 12 / medián eladási ár/m²): "
            + ", ".join(f"{DISTRICT_LABEL[k]}: {v:.2f}%" for k, v in yields.items())
            + "."
        )
    terms = model.set_index("term")
    if "XX_kerulet" in terms.index:
        row = terms.loc["XX_kerulet"]
        findings.append(
            "Hedonikus modell (eladó, log nm-ár, állapot/méret/emelet/zöld kontrollal): a XX. kerület "
            f"{row['effect_pct']:+.1f}% (95% CI {row['effect_ci_low_pct']:+.1f}% … {row['effect_ci_high_pct']:+.1f}%) "
            f"eltérést mutat azonos jellemzők mellett; R² = {model.attrs['r2']:.2f}, n = {model.attrs['n']}."
        )
    condition_terms = terms[terms.index.str.startswith("allapot: ")]
    if not condition_terms.empty:
        best = condition_terms["effect_pct"].idxmax()
        worst = condition_terms["effect_pct"].idxmin()
        findings.append(
            f"Az állapot a legerősebb árképző: a „{REFERENCE_CONDITION}” lakásokhoz képest "
            f"„{best.removeprefix('allapot: ')}” {terms.loc[best, 'effect_pct']:+.0f}%, "
            f"„{worst.removeprefix('allapot: ')}” {terms.loc[worst, 'effect_pct']:+.0f}% négyzetméterár-eltérés."
        )
    if "zold_500m_10pp" in terms.index:
        row = terms.loc["zold_500m_10pp"]
        significant = row["ci_low"] > 0 or row["ci_high"] < 0
        findings.append(
            "Zöldfelület: +10 százalékpont zöld a 500 m-es körzetben "
            f"{row['effect_pct']:+.1f}% (95% CI {row['effect_ci_low_pct']:+.1f}% … {row['effect_ci_high_pct']:+.1f}%) "
            "nm-ár-eltéréssel jár együtt"
            + (" – kimutatható összefüggés." if significant else " – ebben a mintában nem kimutatható.")
        )
    green_district = {
        int(k): v for k, v in frame.groupby("district_id")["green_space_share_pct"].first().to_dict().items()
    }
    if len(green_district) == 2:
        findings.append(
            "Kerületi zöldfelület (OSM-térképezett): XIX: "
            f"{green_district[19]:.1f}%, XX: {green_district[20]:.1f}% – a XX. kerület magasabb értéke főleg "
            "a Duna-parti (Kis-Duna) rétek, erdők miatt van; a hirdetések 500 m-es körzetében átlagosan "
            f"XIX: {stats.loc[('sale', 19), 'mean_green_500m_pct']:.1f}%, "
            f"XX: {stats.loc[('sale', 20), 'mean_green_500m_pct']:.1f}%."
        )
    if station_counts:
        used = sorted(set().union(*[set(v) for v in station_counts.values()]))
        names = ", ".join((station_names or {}).get(item, item).removeprefix("Budapest ") for item in used)
        findings.append(
            "Levegőminőség: a két kerületben nincs saját mérőállomás; a hirdetésekhez szennyezőnként a "
            f"legközelebbi mérőállomás rendelődik, összesen {len(used)} állomás ({names}). "
            f"Átlagos NO₂: XIX {stats.loc[('sale', 19), 'mean_no2']:.1f}, "
            f"XX {stats.loc[('sale', 20), 'mean_no2']:.1f} µg/m³; "
            f"PM10: XIX {stats.loc[('sale', 19), 'mean_pm10']:.1f}, "
            f"XX {stats.loc[('sale', 20), 'mean_pm10']:.1f} µg/m³. "
            "Mindkettő az EU-határérték (40 µg/m³) alatt, de a WHO 2021-es ajánlása (NO₂ 10, PM10 15, PM2.5 5 µg/m³) "
            "felett. A kerületen belüli árkülönbségek magyarázatára az állomássűrűség nem elég – a levegő "
            "kerületi kontextusváltozóként értelmezhető."
        )
    return insights


def insights_markdown(insights: dict[str, Any]) -> str:
    lines = [
        "# ZöldOtthon BI – automatikusan számolt következtetések",
        "",
        f"Generálva: {insights['generated_at']}",
        "",
    ]
    lines += [f"{index}. {text}" for index, text in enumerate(insights["findings"], start=1)]
    model = insights["hedonic_sale_model"]
    lines += [
        "",
        f"## Hedonikus modell (n={model['n']}, R²={model['r2']:.3f})",
        "",
        "| tag | hatás % | 95% CI |",
        "|---|---|---|",
    ]
    for term in model["terms"]:
        if term["term"] == "const":
            continue
        lines.append(
            f"| {term['term']} | {term['effect_pct']:+.1f} | "
            f"{term['effect_ci_low_pct']:+.1f} … {term['effect_ci_high_pct']:+.1f} |"
        )
    return "\n".join(lines) + "\n"


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    return value


def run(settings: Settings) -> Path:
    curated = settings.curated_dir / "property_environment.csv"
    if not curated.exists():
        raise FileNotFoundError(f"Hiányzó curated tábla: {curated}")
    frame = pd.read_csv(curated)
    if frame.get("green_share_500m_pct") is None or frame["green_share_500m_pct"].isna().all():
        payload = {
            "generated_at": utc_now_iso(),
            "rows": int(len(frame)),
            "findings": [],
            "skipped": "no point-level green data (demo mode)",
        }
        write_json(settings.curated_dir / "insights.json", payload)
        return settings.curated_dir / "insights.json"
    stations_path = settings.staging_dir / "stations.csv"
    station_names = (
        pd.read_csv(stations_path, dtype={"station_id": str}).set_index("station_id")["station_name"].to_dict()
        if stations_path.exists()
        else None
    )
    insights = _json_safe(compute_insights(frame, station_names))
    write_json(settings.curated_dir / "insights.json", insights)
    (settings.curated_dir / "insights.md").write_text(insights_markdown(insights), encoding="utf-8")
    return settings.curated_dir / "insights.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Statisztikai következtetések számítása")
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args()
    print(run(Settings.from_env(args.root)))


if __name__ == "__main__":
    main()
