from pathlib import Path

import pytest

from energyoptimizer.config import ConfigError, load_config, parse_config

ROOT = Path(__file__).resolve().parent.parent


def valid() -> dict:
    return {
        "timezone": "Europe/Amsterdam",
        "location": {"latitude": 52.0, "longitude": 5.6},
        "arrays": [{"name": "a", "panels": 4, "panel_wp": 250, "tilt": 35, "azimuth": 180}],
        "solar": {"system_loss": 0.14},
        "tariff": {
            "sourcing_markup": 0.015,
            "energy_tax": 0.0916,
            "feed_in_fee": 0.01,
            "vat": 0.21,
        },
        "planning": {"horizon_hours": 24, "start_granularity_minutes": 60},
    }


def test_repo_config_loads():
    config = load_config(ROOT / "config.example.toml")
    assert len(config.arrays) == 2
    assert config.total_kwp == pytest.approx(10 * 0.255 + 8 * 0.230)
    assert all(a.azimuth == 180 for a in config.arrays)
    assert config.planning.start_granularity_minutes == 60


def test_missing_file():
    with pytest.raises(ConfigError, match="not found"):
        load_config(ROOT / "nope.toml")


def test_requires_arrays():
    data = valid()
    del data["arrays"]
    with pytest.raises(ConfigError, match="arrays"):
        parse_config(data)


def test_rejects_bad_tilt():
    data = valid()
    data["arrays"][0]["tilt"] = 120
    with pytest.raises(ConfigError, match="tilt"):
        parse_config(data)


def test_rejects_unknown_key():
    data = valid()
    data["tariff"]["typo"] = 1
    with pytest.raises(ConfigError, match="tariff"):
        parse_config(data)


def test_missing_section():
    data = valid()
    del data["tariff"]
    with pytest.raises(ConfigError, match="tariff"):
        parse_config(data)
