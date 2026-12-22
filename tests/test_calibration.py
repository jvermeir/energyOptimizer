import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from energyoptimizer.cli import main
from energyoptimizer.config import ConfigError, load_config, parse_config
from energyoptimizer.history import HistoryError, HistoryStore, Reading
from energyoptimizer.solar import SolarForecaster, SolarPoint
from energyoptimizer.solar.calibration import calibrate_array, modelled_between
from energyoptimizer.solar.model import pv_power_kw
from energyoptimizer.solar.openmeteo import OpenMeteoClient

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = load_config(ROOT / "config.example.toml")
ARCHIVE = json.loads((FIXTURES / "openmeteo_archive.json").read_text())
TZ = ZoneInfo("Europe/Amsterdam")
T0 = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)


def hourly_points(kwh_per_hour, hours):
    return [
        SolarPoint(T0 + timedelta(hours=h), T0 + timedelta(hours=h + 1), kwh_per_hour, kwh_per_hour)
        for h in range(hours)
    ]


def reading(array, hours, e_total):
    return Reading(array, T0 + timedelta(hours=hours), e_total)


def test_modelled_between_weights_partial_overlap():
    points = hourly_points(2.0, 4)
    kwh, covered = modelled_between(
        points, T0 + timedelta(minutes=30), T0 + timedelta(hours=2, minutes=30)
    )
    assert kwh == pytest.approx(4.0)
    assert covered == pytest.approx(1.0)


def test_modelled_between_reports_missing_coverage():
    kwh, covered = modelled_between(hourly_points(2.0, 2), T0, T0 + timedelta(hours=4))
    assert kwh == pytest.approx(4.0)
    assert covered == pytest.approx(0.5)


def test_factor_is_measured_over_modelled():
    modelled = hourly_points(1.0, 48)  # 24 kWh per day
    cal = calibrate_array(
        "a", [reading("a", 0, 100), reading("a", 24, 120), reading("a", 48, 140)], modelled
    )
    assert [round(p.ratio, 2) for p in cal.periods] == [0.83, 0.83]
    assert cal.factor == pytest.approx(40 / 48)
    assert cal.days == pytest.approx(2)
    assert not cal.reliable
    assert cal.mean_abs_error == pytest.approx(4 / 20)


def test_bad_periods_are_ignored():
    modelled = hourly_points(1.0, 24)
    readings = [
        reading("a", 0, 100),
        reading("a", 12, 90),
        reading("a", 24, 100),
        reading("a", 72, 200),
    ]
    cal = calibrate_array("a", readings, modelled)
    problems = [p.problem for p in cal.periods]
    assert "went down" in problems[0]  # 100 -> 90
    assert problems[1] is None  # 90 -> 100 over 12 h of data
    assert "covers only" in problems[2]  # beyond the weather data
    assert cal.factor == pytest.approx(10 / 12)


def test_other_arrays_are_not_mixed():
    modelled = hourly_points(1.0, 24)
    readings = [reading("a", 0, 0), reading("a", 24, 12), reading("b", 0, 0), reading("b", 24, 24)]
    assert calibrate_array("a", readings, modelled).factor == pytest.approx(0.5)
    assert calibrate_array("b", readings, modelled).factor == pytest.approx(1.0)


def test_store_roundtrip_and_validation(tmp_path):
    store = HistoryStore(tmp_path / "h.db")
    first = Reading("a", datetime(2026, 12, 1, 20, 0, tzinfo=TZ), 1234.5)
    store.add(first)
    store.add(Reading("a", datetime(2026, 12, 8, 20, 0, tzinfo=TZ), 1250.0))
    assert store.list()[0] == first
    assert len(store.list("a")) == 2 and store.list("other") == []
    with pytest.raises(HistoryError, match="already exists"):
        store.add(first)
    with pytest.raises(HistoryError, match="timezone"):
        store.add(Reading("a", datetime(2026, 12, 9, 20, 0), 1.0))
    with pytest.raises(HistoryError, match="negative"):
        store.add(Reading("a", datetime(2026, 12, 9, 20, 0, tzinfo=TZ), -1.0))


def test_correction_factor_scales_power_before_clipping():
    assert pv_power_kw(1.0, 500, 10, 0.14, correction=1.2) == pytest.approx(
        1.2 * pv_power_kw(1.0, 500, 10, 0.14)
    )
    assert pv_power_kw(1.84, 1000, 10, 0.14, max_ac_kw=1.3, correction=1.5) == 1.3


def test_config_validates_correction_factor():
    data = {
        "timezone": "Europe/Amsterdam",
        "location": {"latitude": 52.0, "longitude": 5.6},
        "arrays": [
            {
                "name": "a",
                "panels": 4,
                "panel_wp": 250,
                "tilt": 35,
                "azimuth": 180,
                "correction_factor": 9,
            }
        ],
        "solar": {"system_loss": 0.14},
        "tariff": {
            "sourcing_markup": 0.015,
            "energy_tax": 0.0916,
            "feed_in_fee": 0.01,
            "vat": 0.21,
        },
        "planning": {"horizon_hours": 24, "start_granularity_minutes": 60},
    }
    with pytest.raises(ConfigError, match="correction_factor"):
        parse_config(data)


def make_forecaster():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=ARCHIVE))
    return SolarForecaster(CONFIG, OpenMeteoClient(httpx.Client(transport=transport)))


def test_historical_by_array_is_uncorrected_and_per_array():
    per_array = make_forecaster().historical_by_array(
        datetime(2026, 11, 10).date(), datetime(2026, 11, 11).date()
    )
    assert set(per_array) == {a.name for a in CONFIG.arrays}
    kwh = {name: sum(p.kwh for p in pts) for name, pts in per_array.items()}
    # same weather, the suntech array (10 panels, 2.55 kWp) is larger than the yingli one (1.84 kWp)
    assert kwh["suntech_stp255"] > kwh["yingli_yl230p_29b"] > 0


def test_cli_reading_and_list(tmp_path, capsys):
    base = ["--config", str(ROOT / "config.example.toml"), "--db", str(tmp_path / "h.db")]
    assert (
        main([*base, "reading", "add", "suntech_stp255", "1000.5", "--at", "2026-11-10T20:00"]) == 0
    )
    assert main([*base, "reading", "list"]) == 0
    out = capsys.readouterr().out
    assert "recorded suntech_stp255" in out and "1000.5 kWh" in out
    assert main([*base, "reading", "add", "nope", "1"]) == 2
    assert (
        main([*base, "reading", "add", "suntech_stp255", "1000.5", "--at", "2026-11-10T20:00"]) == 1
    )


def test_cli_calibrate_needs_two_readings(tmp_path, capsys):
    base = ["--config", str(ROOT / "config.example.toml"), "--db", str(tmp_path / "h.db")]
    assert main([*base, "calibrate"]) == 1
    assert "at least two readings" in capsys.readouterr().out
