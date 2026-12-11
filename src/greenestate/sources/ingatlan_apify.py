"""Az ingatlan.com hirdetések beolvasása (Apify studio-amba/ingatlan-scraper exportok).

Az export minden hirdetésnél tartalmazza az árat, az alapterületet, a
szobaszámot, az állapotot, az emeletet és a címet szövegként, koordinátát
viszont nem. Ez a modul egységes táblává alakítja az exportokat, a Nominatim
geokód-cache-ből koordinátát rendel hozzájuk, a nem valódi lakáshirdetéseket
(szobakiadás, munkásszálló, kiugró értékek) pedig az okkal együtt külön
táblába teszi, ahelyett hogy csendben eldobná őket.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from greenestate.scope import TARGET_DISTRICTS, district_id_from_label

SOURCE_NAME = "ingatlan.com via Apify studio-amba/ingatlan-scraper"
TRANSACTION_TYPES = {"sale": "sale", "rent": "rent", "elado": "sale", "kiado": "rent"}
PROPERTY_TYPES = {"lakas": "lakás", "haz": "ház", "telek": "telek", "iroda": "iroda"}
MISSING_CONDITION = "nincs megadva"
CONDITION_ORDER = (
    "új építésű",
    "újszerű",
    "felújított",
    "jó állapotú",
    "közepes állapotú",
    "felújítandó",
    "befejezetlen",
    MISSING_CONDITION,
)
# Elfogadható négyzetméterár-tartomány (eladó: Ft/m², kiadó: Ft/m²/hó).).
UNIT_PRICE_RANGE = {"sale": (300_000, 3_500_000), "rent": (1_500, 15_000)}
# A 20 m² alatti kiadó hirdetés szinte mindig egy szoba közös lakásban;,
# eladónál 12 m² a legkisebb önálló lakás, ami az adatban előfordul..
MIN_FLAT_AREA_SQM = {"rent": 20.0, "sale": 12.0}
MAX_FLAT_AREA_SQM = 300.0
HOSTEL_PATTERN = re.compile(
    r"munkásszáll|munkasszall|szálláslehetőség|munkáscsoport|ágyas szob|fő (?:kényelmes )?elszállásol",
    re.IGNORECASE,
)


def read_exports(paths: Iterable[Path]) -> pd.DataFrame:
    frames = []
    for path in paths:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(f"Az Apify export nem JSON-tömb: {path}")
        frame = pd.DataFrame(payload)
        frame["source_file"] = Path(path).name
        frames.append(frame)
    if not frames:
        raise FileNotFoundError("Nincs Apify export a megadott helyen.")
    return pd.concat(frames, ignore_index=True)


def street_part(address: object) -> str | None:
    """Kiveszi a címből az utcát: 'Budapest XIX. kerület, Vécsey utca 3.' -> 'Vécsey utca 3.'"""
    if not isinstance(address, str) or "," not in address:
        return None
    part = address.split(",", 1)[1].strip()
    return part or None


def _flag(series: pd.Series) -> pd.Series:
    return series.map(lambda value: value is True or str(value).lower() == "true")


def floor_number(value: object) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip().lower()
    special = {"földszint": 0.0, "szuterén": -1.0, "félemelet": 0.5, "10 felett": 11.0}
    if text in special:
        return special[text]
    try:
        return float(text)
    except ValueError:
        return None


def room_category(total_rooms: float) -> str:
    if pd.isna(total_rooms) or total_rooms <= 0:
        return "ismeretlen"
    if total_rooms <= 1:
        return "1"
    if total_rooms <= 2:
        return "2"
    return "3+"


def normalize(raw: pd.DataFrame, geocodes: pd.DataFrame | None = None) -> pd.DataFrame:
    """Az Apify-mezők átalakítása az ETL egységes hirdetés-sémájára."""
    frame = raw.copy()
    frame["listingId"] = frame["listingId"].astype(str)
    frame = frame.drop_duplicates("listingId", keep="first").reset_index(drop=True)
    whole_rooms = pd.to_numeric(frame.get("rooms"), errors="coerce").fillna(0)
    half_rooms = pd.to_numeric(frame.get("halfRooms"), errors="coerce").fillna(0)
    price = pd.to_numeric(frame["price"], errors="coerce")
    area = pd.to_numeric(frame["surface"], errors="coerce")
    scraped = pd.to_datetime(frame["scrapedAt"], utc=True, errors="coerce").dt.tz_convert("Europe/Budapest")
    district_id = frame["district"].map(district_id_from_label)
    condition = frame["condition"].where(frame["condition"].notna(), MISSING_CONDITION).astype(str).str.strip()
    total_rooms = whole_rooms + half_rooms
    result = pd.DataFrame(
        {
            "listing_id": "IC-" + frame["listingId"],
            "district_id": district_id,
            "district_name": district_id.map(
                lambda value: TARGET_DISTRICTS[int(value)].district_name if pd.notna(value) else None
            ),
            "listed_date": scraped.dt.date,
            "scraped_at": scraped.dt.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "transaction_type": frame["listingType"].map(TRANSACTION_TYPES),
            "property_type": frame["propertyType"].map(PROPERTY_TYPES).fillna(frame["propertyType"]),
            "condition": condition,
            "is_new_build": condition.eq("új építésű"),
            "room_count": whole_rooms + 0.5 * half_rooms,
            "rooms_whole": whole_rooms,
            "rooms_half": half_rooms,
            "room_category": total_rooms.map(room_category),
            "area_sqm": area,
            "price_huf": price,
            "price_per_sqm": (price / area).round(0),
            "price_per_sqm_portal": pd.to_numeric(frame.get("pricePerSqm"), errors="coerce"),
            "street": frame["address"].map(street_part),
            "address": frame["address"],
            "floor": frame.get("floor"),
            "floor_number": frame.get("floor").map(floor_number) if "floor" in frame else None,
            "heating": frame.get("heating"),
            "energy_rating": frame.get("energyRating"),
            "has_balcony": _flag(frame["balcony"]) if "balcony" in frame else False,
            "parking": frame.get("parking"),
            "url": frame.get("url"),
            "description_head": frame.get("description", pd.Series("", index=frame.index)).fillna("").str[:400],
            "source_name": SOURCE_NAME,
            "source_file": frame["source_file"] if "source_file" in frame else "",
            "is_demo": False,
            "is_modelled": False,
        }
    )
    return attach_coordinates(result, geocodes)


def attach_coordinates(listings: pd.DataFrame, geocodes: pd.DataFrame | None) -> pd.DataFrame:
    """Utcaszintű koordináta hozzárendelése; ha nincs geokód, a kerület középpontja kerül be."""
    result = listings.copy()
    result["latitude"] = pd.NA
    result["longitude"] = pd.NA
    result["geocode_level"] = "district_centroid"
    if geocodes is not None and not geocodes.empty:
        cache = geocodes.copy()
        cache["district_id"] = cache["kerulet"].map(district_id_from_label)
        cache = cache.rename(columns={"utca_vagy_kornyek": "street"})
        cache["street"] = cache["street"].astype(str).str.strip()
        cache = cache.drop_duplicates(["district_id", "street"])
        merged = result.drop(columns=["latitude", "longitude", "geocode_level"]).merge(
            cache[["district_id", "street", "latitude", "longitude", "geocode_level"]],
            on=["district_id", "street"],
            how="left",
        )
        merged.index = result.index
        found = merged["latitude"].notna()
        result.loc[found, "latitude"] = merged.loc[found, "latitude"]
        result.loc[found, "longitude"] = merged.loc[found, "longitude"]
        result.loc[found, "geocode_level"] = merged.loc[found, "geocode_level"]
    missing = result["latitude"].isna()
    result.loc[missing, "latitude"] = result.loc[missing, "district_id"].map(
        lambda value: TARGET_DISTRICTS[int(value)].latitude if pd.notna(value) else pd.NA
    )
    result.loc[missing, "longitude"] = result.loc[missing, "district_id"].map(
        lambda value: TARGET_DISTRICTS[int(value)].longitude if pd.notna(value) else pd.NA
    )
    result["latitude"] = pd.to_numeric(result["latitude"], errors="coerce")
    result["longitude"] = pd.to_numeric(result["longitude"], errors="coerce")
    result["location_is_approximate"] = result["geocode_level"].ne("exact")
    return result


def exclusion_reasons(listings: pd.DataFrame) -> pd.Series:
    """Soronként megadja a kizárás okát (pontosvesszővel elválasztva); üres szöveg esetén a sor marad."""
    reasons = pd.Series("", index=listings.index, dtype=object)

    def add(mask: pd.Series, reason: str) -> None:
        mask = mask.fillna(False).astype(bool)
        reasons.loc[mask] = reasons.loc[mask].map(lambda current: f"{current};{reason}" if current else reason)

    add(listings[["price_huf", "area_sqm", "district_id", "transaction_type"]].isna().any(axis=1), "hianyzo_kulcs")
    add(listings["property_type"].ne("lakás"), "nem_lakas")
    minimum_area = listings["transaction_type"].map(MIN_FLAT_AREA_SQM).fillna(max(MIN_FLAT_AREA_SQM.values()))
    add(listings["area_sqm"] < minimum_area, "szobakiadas_vagy_mikro_alapterulet")
    add(listings["area_sqm"] > MAX_FLAT_AREA_SQM, "tul_nagy_alapterulet")
    text = listings.get("description_head", pd.Series("", index=listings.index)).fillna("")
    add(listings["transaction_type"].eq("rent") & text.str.contains(HOSTEL_PATTERN), "munkasszallo_csoportos_szallas")
    for transaction, (low, high) in UNIT_PRICE_RANGE.items():
        in_type = listings["transaction_type"].eq(transaction)
        add(in_type & ~listings["price_per_sqm"].between(low, high), "nm_ar_tartomanyon_kivul")
    return reasons


def split_clean(listings: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    reasons = exclusion_reasons(listings)
    excluded = listings.loc[reasons.ne("")].assign(exclusion_reason=reasons[reasons.ne("")])
    kept = listings.loc[reasons.eq("")].reset_index(drop=True)
    return kept, excluded.reset_index(drop=True)
