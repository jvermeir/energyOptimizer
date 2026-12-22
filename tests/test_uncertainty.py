import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from energyoptimizer.appliances.profile import parse_profile
from energyoptimizer.cli import show_plan
from energyoptimizer.config import ConfigError, load_config, parse_config
from energyoptimizer.optimizer import compare_scenarios
from energyoptimizer.prices import PricePoint
from energyoptimizer.solar import SolarForecaster, SolarPoint, SolarSourceError
from energyoptimizer.solar.openmeteo import OpenMeteoClient, parse_models

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "openmeteo_forecast_models.json").read_text()
)
CONFIG = load_config(ROOT / "config.example.toml")
TZ = ZoneInfo("Europe/Amsterdam")
T0 = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


def forecaster(config=CONFIG, payload=FIXTURE):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
    return SolarForecaster(config, OpenMeteoClient(httpx.Client(transport=transport)))


def test_parse_models_reads_suffixed_variables():
    models = list(CONFIG.solar_models)
    parsed = parse_models(FIXTURE, models)
    assert set(parsed) == set(models)
    assert all(len(series) == 192 for series in parsed.values())


def test_parse_models_drops_unknown_and_empty_models():
    payload = json.loads(json.dumps(FIXTURE))
    block = payload["minutely_15"]
    block["global_tilted_irradiance_icon_eu"] = [None] * 192
    parsed = parse_models(payload, [*CONFIG.solar_models, "not_a_model"])
    assert "icon_eu" not in parsed and "not_a_model" not in parsed
    assert "gfs_seamless" in parsed


def test_scenarios_are_ordered_and_models_disagree():
    scenarios = forecaster().forecast_scenarios(2)
    low, median, high = (scenarios[n] for n in ("low", "median", "high"))
    assert len(low) == len(median) == len(high) > 0
    assert all(a.kw <= b.kw <= c.kw + 1e-12 for a, b, c in zip(low, median, high, strict=True))
    totals = [sum(p.kwh for p in s) for s in (low, median, high)]
    assert totals[0] < totals[1] < totals[2]


def test_forecast_uses_the_median():
    f = forecaster()
    assert [p.kw for p in f.forecast(2)] == [p.kw for p in f.forecast_scenarios(2)["median"]]


def test_single_model_when_none_configured():
    single = replace(CONFIG, solar_models=())
    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "openmeteo_forecast.json").read_text()
    )
    scenarios = forecaster(single, payload).forecast_scenarios(2)
    assert scenarios["low"] is scenarios["median"] is scenarios["high"]


def test_no_model_data_raises():
    payload = {"minutely_15": {"time": ["2026-12-20T00:15"]}}
    with pytest.raises(SolarSourceError, match="none of the weather models"):
        forecaster(payload=payload).forecast_scenarios(2)


def test_config_models_validation():
    data = {
        "timezone": "Europe/Amsterdam",
        "location": {"latitude": 52.0, "longitude": 5.6},
        "arrays": [{"name": "a", "panels": 4, "panel_wp": 250, "tilt": 35, "azimuth": 180}],
        "solar": {"system_loss": 0.14, "models": "icon_eu"},
        "tariff": {
            "sourcing_markup": 0.015,
            "energy_tax": 0.0916,
            "feed_in_fee": 0.01,
            "vat": 0.21,
        },
        "planning": {"horizon_hours": 24, "start_granularity_minutes": 60},
    }
    with pytest.raises(ConfigError, match="models"):
        parse_config(data)
    data["solar"]["models"] = ["icon_eu"]
    assert parse_config(data).solar_models == ("icon_eu",)
    del data["solar"]["models"]
    assert parse_config(data).solar_models == ()


def prices(hours=48):
    return [
        PricePoint(T0 + h * HOUR, T0 + (h + 1) * HOUR, 0.10, 0.30, "test") for h in range(hours)
    ]


def sun(kw_by_hour, hours=48):
    return [
        SolarPoint(T0 + h * HOUR, T0 + (h + 1) * HOUR, kw_by_hour(h), kw_by_hour(h))
        for h in range(hours)
    ]


PROFILE = parse_profile({"name": "p", "interval_minutes": 15, "power_w": [1000] * 8})


def test_compare_scenarios_regret_and_robust_choice():
    # low scenario: sun at hours 4-6; high scenario: sun at hours 8-10; median: both, weaker
    scenarios = {
        "low": sun(lambda h: 1.0 if 4 <= h < 6 else 0),
        "median": sun(lambda h: 0.5 if 4 <= h < 10 else 0),
        "high": sun(lambda h: 1.0 if 8 <= h < 10 else 0),
    }
    result = compare_scenarios(PROFILE, prices(), scenarios, CONFIG.tariff, T0, 24, TZ)
    assert result.ranked["low"][0].delay == timedelta(hours=4)
    assert result.ranked["high"][0].delay == timedelta(hours=8)
    start_low_best = result.ranked["low"][0].start
    low, high = result.cost_range(start_low_best)
    assert low < high  # the same start costs less in its own scenario
    assert result.robust_start is not None
    assert result.regret[result.robust_start] == min(result.regret.values())
    assert result.regret[result.robust_start] <= result.regret[start_low_best]


class StubPrices:
    def get_prices(self, start, end):
        return prices()


class BandStub:
    def forecast_scenarios(self, days=2):
        return {
            "low": sun(lambda h: 0),
            "median": sun(lambda h: 1.0 if 6 <= h < 12 else 0),
            "high": sun(lambda h: 1.5 if 6 <= h < 12 else 0),
        }


def test_show_plan_prints_uncertainty(capsys):
    assert show_plan(CONFIG, PROFILE, StubPrices(), BandStub(), T0, None, 3) == 0
    out = capsys.readouterr().out
    assert "cost range (sun low..high)" in out
    assert "Sun uncertainty (5 weather models" in out
    assert "low sun:" in out and "high sun:" in out
    assert "most robust" in out.lower()
