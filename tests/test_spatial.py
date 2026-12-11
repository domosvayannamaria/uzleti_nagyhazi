from __future__ import annotations

import pandas as pd

from greenestate.jobs.transform import _nearest_station
from greenestate.utils import haversine_km


def test_haversine_and_nearest_station_are_geographically_correct():
    assert haversine_km(47.5, 19.05, 47.5, 19.05) == 0
    properties = pd.DataFrame([{"latitude": 47.5001, "longitude": 19.0501}])
    stations = pd.DataFrame(
        [
            {"station_id": "near", "station_name": "Közeli", "latitude": 47.5, "longitude": 19.05},
            {"station_id": "far", "station_name": "Távoli", "latitude": 47.6, "longitude": 19.2},
        ]
    )
    result = _nearest_station(properties, stations)
    assert result.loc[0, "station_id"] == "near"
    assert result.loc[0, "station_distance_km"] < 0.1
