from __future__ import annotations

import pandas as pd

from greenestate.config import PROJECT_ROOT
from greenestate.sources.ingatlan_apify import (
    floor_number,
    normalize,
    read_exports,
    room_category,
    split_clean,
    street_part,
)

APIFY_DIR = PROJECT_ROOT / "data" / "input" / "apify"


def _raw(**overrides):
    row = {
        "listingId": "1",
        "price": 50_000_000,
        "pricePerSqm": 1_000_000,
        "listingType": "sale",
        "propertyType": "lakas",
        "address": "Budapest XIX. kerület, Vécsey utca 3.",
        "district": "XIX. kerület",
        "rooms": 2,
        "halfRooms": 1,
        "surface": 50,
        "floor": "földszint",
        "condition": None,
        "balcony": True,
        "url": "https://ingatlan.com/1",
        "description": "Csendes lakás",
        "scrapedAt": "2026-11-28T10:00:00Z",
    }
    row.update(overrides)
    return row


def test_field_helpers():
    assert street_part("Budapest XX. kerület, Ady Endre utca") == "Ady Endre utca"
    assert street_part("Budapest") is None
    assert floor_number("földszint") == 0 and floor_number("3") == 3 and floor_number("10 felett") == 11
    assert floor_number(None) is None
    assert [room_category(v) for v in (1, 1.5, 2, 3.5, 0)] == ["1", "2", "2", "3+", "ismeretlen"]


def test_normalize_maps_fields_and_deduplicates():
    raw = pd.DataFrame([_raw(), _raw(), _raw(listingId="2", district="XX. kerület", listingType="rent", price=200_000)])
    frame = normalize(raw)
    assert len(frame) == 2
    first = frame.iloc[0]
    assert first["listing_id"] == "IC-1"
    assert first["district_id"] == 19
    assert first["room_count"] == 2.5
    assert first["price_per_sqm"] == 1_000_000
    assert first["condition"] == "nincs megadva"
    assert first["floor_number"] == 0
    assert frame.iloc[1]["transaction_type"] == "rent" and frame.iloc[1]["district_id"] == 20


def test_exclusion_rules_keep_micro_sale_flats_but_drop_room_rentals_and_hostels():
    raw = pd.DataFrame(
        [
            _raw(listingId="ok"),
            _raw(listingId="micro_sale", surface=16, price=25_000_000),
            _raw(listingId="room_rent", listingType="rent", surface=15, price=90_000),
            _raw(listingId="hostel", listingType="rent", surface=60, price=300_000, description="Munkásszálló 20 főre"),
            _raw(listingId="too_cheap", price=5_000_000),
        ]
    )
    kept, excluded = split_clean(normalize(raw))
    assert set(kept["listing_id"]) == {"IC-ok", "IC-micro_sale"}
    reasons = dict(zip(excluded["listing_id"], excluded["exclusion_reason"], strict=True))
    assert "szobakiadas_vagy_mikro_alapterulet" in reasons["IC-room_rent"]
    assert "munkasszallo_csoportos_szallas" in reasons["IC-hostel"]
    assert "nm_ar_tartomanyon_kivul" in reasons["IC-too_cheap"]


def test_real_exports_are_complete_and_mostly_kept():
    raw = read_exports(sorted(APIFY_DIR.glob("*.json")))
    geocodes = pd.read_csv(PROJECT_ROOT / "data" / "input" / "geocode_cache.csv")
    kept, excluded = split_clean(normalize(raw, geocodes))
    assert len(kept) + len(excluded) == 762
    assert len(kept) == 747
    assert kept[["latitude", "longitude"]].notna().all().all()
    assert kept["latitude"].between(47.40, 47.48).all() and kept["longitude"].between(19.07, 19.19).all()
