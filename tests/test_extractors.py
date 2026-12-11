from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd

from greenestate.config import Settings
from greenestate.demo import generate_demo_data
from greenestate.jobs.extract_openaq import run as extract_air_environment
from greenestate.jobs.extract_real_estate import run as extract_real_estate
from greenestate.utils import sha256_file


def test_offline_extractors_preserve_provenance_and_create_raw_manifest(tmp_path):
    settings = Settings.from_env(tmp_path)
    generate_demo_data(settings)
    property_path = extract_real_estate(settings, demo=True)
    _, measurement_path, green_path = extract_air_environment(settings, live=False, demo=True)

    properties = pd.read_csv(property_path)
    measurements = pd.read_csv(measurement_path)
    green = pd.read_csv(green_path)
    assert properties["is_demo"].all() and properties["is_modelled"].all()
    assert measurements["is_demo"].all() and measurements["is_modelled"].all()
    assert measurements["source_name"].eq("synthetic_offline_air_demo").all()
    assert "pm10" in set(measurements["pollutant"])
    assert (measurements["original_unit"] == measurements["canonical_unit"]).all()
    assert len(green) == 2 and set(green["district_id"]) == {19, 20} and green["is_demo"].all()

    manifest = json.loads((settings.raw_dir / "manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["snapshots"].values():
        raw_path = settings.raw_dir / entry["file"]
        assert raw_path.exists()
        assert entry["sha256"] == sha256_file(raw_path)


def test_live_openaq_uses_daily_sensor_endpoint_with_date_parameters(monkeypatch):
    from greenestate.jobs import extract_openaq

    calls = []

    def fake_get_json(url, params, api_key):
        calls.append((url, params, api_key))
        if url.endswith("/locations"):
            return {
                "results": [
                    {
                        "id": 1,
                        "name": "Test station",
                        "coordinates": {"latitude": 47.5, "longitude": 19.05},
                        "sensors": [{"id": 10, "parameter": {"name": "pm10", "units": "µg/m³"}}],
                    }
                ]
            }
        return {
            "results": [
                {
                    "period": {"datetimeFrom": {"utc": datetime.now(UTC).strftime("%Y-%m-%dT00:00:00Z")}},
                    "value": 20.0,
                    "coverage": {"percentComplete": 95.8},
                }
            ]
        }

    monkeypatch.setattr(extract_openaq, "_get_json", fake_get_json)
    stations, measurements = extract_openaq._extract_live("secret")
    assert len(stations) == 1
    assert stations[0]["station_id"] == "OAQ-1"
    assert measurements[0]["pollutant"] == "pm10"
    assert measurements[0]["aggregation"] == "daily_mean"
    assert measurements[0]["data_coverage_pct"] == 95.8
    assert calls[1][0].endswith("/sensors/10/days")
    assert all(call[2] == "secret" for call in calls)
    measurement_params = calls[1][1]
    # a /days végpont csak dátumszűrőt fogad el, a datetime_* paramétert figyelmen kívül hagyná
    assert "date_from" in measurement_params and "date_to" in measurement_params
    assert "datetime_from" not in measurement_params and "datetime_to" not in measurement_params


def test_live_openaq_without_key_fails_with_clear_message():
    import pytest

    from greenestate.jobs import extract_openaq

    with pytest.raises(PermissionError, match="OPENAQ_API_KEY"):
        extract_openaq._extract_live(None)


def test_default_air_source_is_official_olm_annual_means(tmp_path):
    import shutil

    from greenestate.config import PROJECT_ROOT

    settings = Settings.from_env(tmp_path)
    settings.ensure_directories()
    for name in ("air_olm_2024.json", "green_space.csv", "green_points.csv"):
        shutil.copy(PROJECT_ROOT / "data" / "input" / name, settings.input_dir / name)
    stations_path, measurement_path, green_path = extract_air_environment(settings, live=False)
    stations = pd.read_csv(stations_path)
    measurements = pd.read_csv(measurement_path)
    assert len(stations) == 11 and stations["station_id"].str.startswith("OLM-").all()
    assert len(measurements) == 30
    assert set(measurements["aggregation"]) == {"annual_mean_2024"}
    assert not measurements["is_demo"].any()
    assert {"pm25", "pm10", "no2"} <= set(measurements["pollutant"])
    green = pd.read_csv(green_path)
    assert not green["is_demo"].astype(str).eq("True").any()
    assert (settings.staging_dir / "green_points.csv").exists()


def test_live_openaq_retries_timeouts_and_skips_failing_sensor(monkeypatch):
    from unittest.mock import MagicMock

    import requests

    from greenestate.jobs import extract_openaq

    monkeypatch.setattr(extract_openaq.time, "sleep", lambda seconds: None)
    timeout = MagicMock(status_code=408, reason="Request Timeout", headers={})
    ok = MagicMock(status_code=200)
    ok.json.return_value = {"ok": True}
    responses = [timeout, timeout, ok]
    monkeypatch.setattr(extract_openaq.requests, "get", lambda *args, **kwargs: responses.pop(0))
    assert extract_openaq._get_json("https://example.test", {}, "key") == {"ok": True}

    def fake_get_json(url, params, api_key):
        if url.endswith("/locations"):
            return {
                "results": [
                    {
                        "id": 1,
                        "name": "Ref",
                        "isMonitor": True,
                        "coordinates": {"latitude": 47.45, "longitude": 19.1},
                        "sensors": [
                            {"id": 10, "parameter": {"name": "no2", "units": "µg/m³"}},
                            {"id": 11, "parameter": {"name": "pm10", "units": "µg/m³"}},
                        ],
                    },
                    {"id": 2, "name": "Low-cost", "isMonitor": False, "coordinates": {}, "sensors": []},
                ]
            }
        if "/sensors/11/" in url:
            raise requests.HTTPError("408")
        return {"results": [{"period": {"datetimeFrom": {"utc": params["date_from"] + "T00:00:00Z"}}, "value": 20.0}]}

    monkeypatch.setattr(extract_openaq, "_get_json", fake_get_json)
    failures = []
    stations, measurements = extract_openaq._extract_live("key", days=200, failures=failures)
    assert [item["station_id"] for item in stations] == ["OAQ-1"]
    assert {item["pollutant"] for item in measurements} == {"no2"}
    assert len(measurements) == 3  # 200 nap = három 90 napos részlet
    assert len(failures) == 3 and all(item["pollutant"] == "pm10" for item in failures)


def test_live_openaq_drops_nulls_mobile_units_and_eea_duplicates(monkeypatch):
    from greenestate.jobs import extract_openaq

    def location(id_, name, provider, lat, lon):
        return {
            "id": id_,
            "name": name,
            "isMonitor": True,
            "provider": {"name": provider},
            "coordinates": {"latitude": lat, "longitude": lon},
            "sensors": [{"id": id_ * 10, "parameter": {"name": "no2", "units": "µg/m³"}}],
        }

    def fake_get_json(url, params, api_key):
        if url.endswith("/locations"):
            return {
                "results": [
                    location(1, "Budapest Teleki tér", "Hungary National Meteorological Service", 47.4921, 19.0878),
                    location(2, '"Budapest Teleki"', "EEA", 47.4919, 19.0878),
                    location(3, "OMSZ LRK Mobil", "Hungary National Meteorological Service", 47.45, 19.04),
                ]
            }
        start = params["date_from"]
        return {
            "results": [
                {"period": {"datetimeFrom": {"utc": f"{start}T00:00:00Z"}}, "value": 25.0},
                {"period": {"datetimeFrom": {"utc": "2016-12-11T23:00:00Z"}}, "value": 30.0},
                {"period": {"datetimeFrom": {"utc": f"{start}T12:00:00Z"}}, "value": None},
            ]
        }

    monkeypatch.setattr(extract_openaq, "_get_json", fake_get_json)
    cleaning = {}
    stations, measurements = extract_openaq._extract_live("key", days=30, cleaning=cleaning)
    assert [item["station_id"] for item in stations] == ["OAQ-1"]
    assert all(item["value"] == 25.0 for item in measurements)
    assert cleaning["null_values_dropped"] == 1 and cleaning["out_of_window_dropped"] == 1
    assert {item["reason"].split(":")[0] for item in cleaning["dropped_stations"]} == {
        "eea_duplikatum",
        "mobil_vagy_koordinata_nelkuli",
    }
