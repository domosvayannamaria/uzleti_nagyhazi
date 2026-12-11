from __future__ import annotations

import json

import pandas as pd

from greenestate.config import PROJECT_ROOT, Settings
from greenestate.demo import generate_demo_data


def test_demo_generator_is_deterministic_and_covers_required_dimensions(tmp_path):
    first = Settings.from_env(tmp_path / "first")
    second = Settings.from_env(tmp_path / "second")
    first_paths = generate_demo_data(first)
    second_paths = generate_demo_data(second)

    for first_path, second_path in zip(first_paths, second_paths, strict=True):
        assert first_path.read_bytes() == second_path.read_bytes()
        committed = (PROJECT_ROOT / "data" / "demo" / first_path.name).read_bytes()
        assert first_path.read_bytes().replace(b"\r\n", b"\n") == committed.replace(b"\r\n", b"\n")
    properties = pd.read_csv(first_paths[0])
    environment = json.loads(first_paths[1].read_text(encoding="utf-8"))
    green = pd.read_csv(first_paths[2])
    assert len(properties) == 96
    assert set(properties["district_id"]) == {19, 20}
    assert properties["transaction_type"].value_counts().to_dict() == {"sale": 48, "rent": 48}
    assert properties["property_type"].nunique() == 4
    assert properties["condition"].nunique() == 3
    assert properties["room_count"].nunique() > 3
    assert properties["listed_date"].nunique() == 6
    assert properties["is_demo"].all() and properties["is_modelled"].all()
    assert len(environment["stations"]) == 8
    assert len(environment["measurements"]) == 192
    assert {row["pollutant"] for row in environment["measurements"]} == {"pm25", "pm10", "no2", "o3"}
    assert len(green) == 2
    assert set(green["district_id"]) == {19, 20}
    assert green["is_demo"].all() and green["source_name"].eq("synthetic_demo_green_space").all()
