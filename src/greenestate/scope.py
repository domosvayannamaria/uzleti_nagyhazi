"""A vizsgált két kerület (XIX. és XX.) adatai egy helyen."""

from __future__ import annotations

from dataclasses import dataclass
from numbers import Real


@dataclass(frozen=True)
class TargetDistrict:
    district_id: int
    district_name: str
    latitude: float
    longitude: float


TARGET_DISTRICTS: dict[int, TargetDistrict] = {
    # A kerülethatárok (OSM) területtel súlyozott középpontjai.
    19: TargetDistrict(19, "XIX. kerület", 47.449293, 19.143947),
    20: TargetDistrict(20, "XX. kerület", 47.433296, 19.120884),
}
TARGET_DISTRICT_NAMES: dict[int, str] = {
    district_id: district.district_name for district_id, district in TARGET_DISTRICTS.items()
}
TARGET_DISTRICT_IDS = frozenset(TARGET_DISTRICTS)
ROMAN_TO_DISTRICT_ID = {"XIX": 19, "XX": 20}


def district_id_from_label(label: object) -> int | None:
    """Kerületszám a kerület nevéből, pl. 'Budapest XX. kerület' -> 20."""
    text = str(label or "").upper()
    for roman, district_id in sorted(ROMAN_TO_DISTRICT_ID.items(), key=lambda item: -len(item[0])):
        if f"{roman}." in text:
            return district_id
    return None


def district_name_matches(district_id: object, district_name: object) -> bool:
    """Igaz, ha a kerületszám és a kerületnév összeillik."""
    if isinstance(district_id, Real):
        numeric_id = float(district_id)
    elif isinstance(district_id, str):
        try:
            numeric_id = float(district_id)
        except ValueError:
            return False
    else:
        return False
    if not numeric_id.is_integer():
        return False
    expected_name = TARGET_DISTRICT_NAMES.get(int(numeric_id))
    return expected_name is not None and str(district_name).strip() == expected_name
