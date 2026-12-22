import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from energyoptimizer.config import load_config
from energyoptimizer.solar import SolarForecaster, SolarSourceError
from energyoptimizer.solar.model import cell_temperature, pv_power_kw
from energyoptimizer.solar.openmeteo import OpenMeteoClient, compass_to_open_meteo, parse_series

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = load_config(ROOT / "config.example.toml")
SINGLE = replace(CONFIG, solar_models=())  # single best_match forecast
FORECAST = json.loads((FIXTURES / "openmeteo_forecast.json").read_text())
ARCHIVE = json.loads((FIXTURES / "openmeteo_archive.json").read_text())


def client(handler) -> OpenMeteoClient:
    return OpenMeteoClient(httpx.Client(transport=httpx.MockTransport(handler)))


def test_compass_conversion():
    assert compass_to_open_meteo(180) == 0  # south
    assert compass_to_open_meteo(90) == -90  # east
    assert compass_to_open_meteo(270) == 90  # west


def test_pv_power_standard_conditions():
    # 1 kWp at 1000 W/m2 and 25 C cell temperature, no losses -> 1 kW
    assert pv_power_kw(1.0, 1000, 25 - cell_temperature(0, 1000), 0.0) == pytest.approx(1.0)


def test_pv_power_zero_without_sun():
    assert pv_power_kw(3.0, 0, 10, 0.14) == 0.0


def test_pv_power_is_clipped_at_inverter_limit():
    assert pv_power_kw(1.84, 1000, 10, 0.14) > 1.3
    assert pv_power_kw(1.84, 1000, 10, 0.14, max_ac_kw=1.3) == 1.3


def test_repo_config_has_inverter_limits():
    assert [a.inverter_ac_w for a in CONFIG.arrays] == [None, None]  # unknown, see config.toml


def test_pv_power_heat_reduces_output():
    assert pv_power_kw(3.0, 800, 30, 0.14) < pv_power_kw(3.0, 800, 0, 0.14)


def test_parse_forecast_labels_values_with_interval_end():
    points = parse_series(FORECAST)
    assert len(points) == 192
    first = points[0]
    assert (first.end - first.start).total_seconds() == 900
    assert first.end == datetime.fromisoformat(FORECAST["minutely_15"]["time"][0]).replace(
        tzinfo=UTC
    )


def test_parse_archive_is_hourly():
    points = parse_series(ARCHIVE)
    assert points and (points[0].end - points[0].start).total_seconds() == 3600


def test_parse_skips_missing_values():
    payload = {
        "hourly": {
            "time": ["2026-11-10T00:00"],
            "global_tilted_irradiance": [None],
            "temperature_2m": [5.0],
        }
    }
    assert parse_series(payload) == []


def test_unexpected_shape_raises():
    with pytest.raises(SolarSourceError):
        parse_series({"nothing": 1})


def test_forecast_sums_arrays_and_requests_one_orientation():
    requests = []

    def handler(request: httpx.Request):
        requests.append(request)
        return httpx.Response(200, json=FORECAST)

    points = SolarForecaster(SINGLE, client(handler)).forecast(2)
    assert len(requests) == 1  # both arrays share tilt and azimuth
    params = dict(requests[0].url.params)
    assert float(params["azimuth"]) == 0 and float(params["tilt"]) == 50
    peak = max(points, key=lambda p: p.kw)
    assert 0 < peak.kw <= CONFIG.total_kwp  # below installed capacity
    assert peak.kwh == pytest.approx(peak.kw * 0.25)
    night = [p for p in points if p.start.hour == 0]
    assert all(p.kw == 0 for p in night)


def test_historical_uses_archive_endpoint():
    seen = []

    def handler(request: httpx.Request):
        seen.append(str(request.url))
        return httpx.Response(200, json=ARCHIVE)

    points = SolarForecaster(CONFIG, client(handler)).historical(
        date(2026, 11, 10), date(2026, 11, 11)
    )
    assert "archive-api" in seen[0] and points


def test_http_error_raises():
    with pytest.raises(SolarSourceError):
        SolarForecaster(SINGLE, client(lambda r: httpx.Response(500))).forecast()
