from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

from energyoptimizer.appliances import ProfileError, load_profile, load_profiles
from energyoptimizer.appliances.profile import parse_profile
from energyoptimizer.cli import main

ROOT = Path(__file__).resolve().parent.parent


def valid() -> dict:
    return {"name": "x", "interval_minutes": 15, "power_w": [1000, 500, 100, 100]}


def test_dishwasher_profile():
    p = load_profile(ROOT / "profiles" / "dishwasher_eco.toml")
    assert p.duration == timedelta(hours=3, minutes=30)
    assert len(p.power_w) == 14
    assert p.energy_kwh == pytest.approx(0.92)
    assert p.start_granularity_minutes == 60
    # heaviest in first and last 30 minutes
    assert min(p.power_w[:2]) > max(p.power_w[2:12])
    assert min(p.power_w[-2:]) > max(p.power_w[2:12])
    assert p.fits_window(datetime(2026, 12, 20, 23, 0))  # no window: any start


def test_washing_machine_window():
    p = load_profile(ROOT / "profiles" / "washing_machine_low_temp.toml")
    assert p.energy_kwh == pytest.approx(0.65)
    assert p.window_start == time(8, 0) and p.window_end == time(18, 0)
    assert p.fits_window(datetime(2026, 12, 20, 8, 0))
    assert p.fits_window(datetime(2026, 12, 20, 16, 0))  # ends exactly 18:00
    assert not p.fits_window(datetime(2026, 12, 20, 16, 15))
    assert not p.fits_window(datetime(2026, 12, 20, 7, 45))


def test_load_all_profiles():
    profiles = load_profiles(ROOT / "profiles")
    assert set(profiles) == {"dishwasher_eco", "washing_machine_low_temp"}


@pytest.mark.parametrize(
    "change, message",
    [
        ({"power_w": []}, "non-empty"),
        ({"power_w": [0, 0]}, "some power"),
        ({"power_w": [100, -5]}, ">= 0"),
        ({"power_w": [100, "x"]}, ">= 0"),
        ({"interval_minutes": 10}, "interval_minutes"),
        ({"start_granularity_minutes": 20}, "multiple"),
        ({"window_start": "08:00"}, "together"),
        ({"window_start": "18:00", "window_end": "08:00"}, "before"),
        ({"window_start": "8am", "window_end": "18:00"}, "time"),
        ({"window_start": "08:00", "window_end": "08:30"}, "longer"),
        ({"typo": 1}, "unknown"),
    ],
)
def test_invalid_profiles(change, message):
    data = valid() | change
    with pytest.raises(ProfileError, match=message):
        parse_profile(data)


def test_missing_key():
    data = valid()
    del data["name"]
    with pytest.raises(ProfileError, match="name"):
        parse_profile(data)


def test_missing_file_and_directory(tmp_path):
    with pytest.raises(ProfileError, match="not found"):
        load_profile(tmp_path / "nope.toml")
    with pytest.raises(ProfileError, match="directory"):
        load_profiles(tmp_path / "nope")


def test_duplicate_names_rejected(tmp_path):
    for n in ("a", "b"):
        (tmp_path / f"{n}.toml").write_text(
            'name = "same"\ninterval_minutes = 15\npower_w = [100]\n'
        )
    with pytest.raises(ProfileError, match="duplicate"):
        load_profiles(tmp_path)


def test_cli_lists_appliances(capsys):
    args = [
        "--config",
        str(ROOT / "config.example.toml"),
        "--profiles",
        str(ROOT / "profiles"),
        "appliances",
    ]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "dishwasher_eco: 3 h 30 min, 0.92 kWh" in out
    assert "window 08:00-18:00" in out
