from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from energyoptimizer.cli import main
from energyoptimizer.config import load_config
from energyoptimizer.usage import (
    UsageError,
    base_load_w,
    load_usage,
    monthly_summary,
    to_price_points,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG = load_config(ROOT / "config.example.toml")
TZ = ZoneInfo("Europe/Amsterdam")
HEADER = (
    "EAN;Datum;Van;Tot;Btw-percentage;Verbruik in kWh;Marktprijs (excl btw) in EUR/kWh;"
    "Teruglevering in kWh"
)


def write(path: Path, rows: list[str], bom: bool = True) -> None:
    path.write_text(("\ufeff" if bom else "") + "\n".join([HEADER, *rows]) + "\n", encoding="utf-8")


def row(day, van, tot, imp, mkt, exp="0,000000"):
    return f"871000000000000000;{day};{van};{tot};21%;{imp};{mkt};{exp}"


def test_parse_quarter_hours_numbers_and_bom(tmp_path):
    write(
        tmp_path / "a.csv",
        [
            row("2026-11-01", "00:00", "00:15", "0,034000", "0,25739"),
            row("2026-11-01", "23:45", "00:00", "1.234,5", "0,159", "0,5"),
        ],
    )
    slots = load_usage(tmp_path)
    assert len(slots) == 2
    first, last = slots
    assert first.start == datetime(2026, 11, 1, 0, 0, tzinfo=TZ).astimezone(UTC)
    assert first.hours == pytest.approx(0.25)
    assert first.import_kwh == pytest.approx(0.034) and first.market == pytest.approx(0.25739)
    assert last.import_kwh == pytest.approx(1234.5)  # thousands dot, decimal comma
    assert last.end - last.start == timedelta(minutes=15)  # "Tot 00:00" is the next midnight
    assert last.export_kwh == pytest.approx(0.5)


def test_hourly_rows_and_sorting_across_files(tmp_path):
    write(tmp_path / "b.csv", [row("2026-02-01", "00:00", "01:00", "0,2", "0,1")])
    write(tmp_path / "a.csv", [row("2026-03-01", "00:00", "01:00", "0,3", "0,2")])
    slots = load_usage(tmp_path)
    assert [s.hours for s in slots] == [1.0, 1.0]
    assert slots[0].start < slots[1].start  # Feb before Mar although file a.csv sorts first


def test_repeated_hour_when_clock_goes_back(tmp_path):
    rows = [
        row("2026-10-25", "02:00", "03:00", "0,1", "0,1"),
        row("2026-10-25", "02:00", "03:00", "0,2", "0,1"),
    ]
    write(tmp_path / "a.csv", rows)
    slots = load_usage(tmp_path)
    assert slots[1].start - slots[0].start == timedelta(hours=1)  # 02:00 CEST then 02:00 CET


def test_errors(tmp_path):
    with pytest.raises(UsageError, match="not found"):
        load_usage(tmp_path / "nope")
    with pytest.raises(UsageError, match="no .csv"):
        load_usage(tmp_path)
    (tmp_path / "bad.csv").write_text("a;b\n1;2\n")
    with pytest.raises(UsageError, match="missing columns"):
        load_usage(tmp_path)
    write(tmp_path / "bad.csv", [row("2026-13-45", "00:00", "00:15", "0,1", "0,1")])
    with pytest.raises(UsageError, match="line 2"):
        load_usage(tmp_path)


def test_price_points_use_tariff(tmp_path):
    write(tmp_path / "a.csv", [row("2026-11-01", "00:00", "01:00", "0,1", "0,20")])
    point = to_price_points(load_usage(tmp_path), CONFIG.tariff)[0]
    t = CONFIG.tariff
    assert point.market == pytest.approx(0.20)
    assert point.buy == pytest.approx((0.20 + t.sourcing_markup + t.energy_tax) * 1.21)
    assert point.minutes == 60


def test_base_load_uses_dark_hours_only(tmp_path):
    rows = [
        row(
            "2026-11-01",
            f"{h:02d}:00",
            f"{(h + 1) % 24:02d}:00",
            "0,150" if h < 6 else "2,0",
            "0,1",
        )
        for h in range(0, 12)
    ]
    write(tmp_path / "a.csv", rows)
    slots = load_usage(tmp_path)
    assert base_load_w(slots, TZ) == pytest.approx(150)  # 0.15 kWh in an hour = 150 W


def test_monthly_summary(tmp_path):
    write(
        tmp_path / "a.csv",
        [
            row("2026-11-01", "00:00", "01:00", "1,0", "0,1", "0,5"),
            row("2026-11-01", "12:00", "13:00", "0,0", "0,1", "2,5"),
            row("2026-12-01", "00:00", "01:00", "3,0", "0,1"),
        ],
    )
    nov, dec = monthly_summary(load_usage(tmp_path), TZ)
    assert (nov.month, nov.import_kwh, nov.export_kwh, nov.peak_export_kw) == (
        "2026-11",
        1.0,
        3.0,
        2.5,
    )
    assert dec.import_kwh == 3.0


def test_cli_usage(tmp_path, capsys):
    write(tmp_path / "a.csv", [row("2026-11-01", "00:00", "01:00", "1,0", "0,1", "0,5")])
    assert (
        main(["--config", str(ROOT / "config.example.toml"), "usage", "--data", str(tmp_path)]) == 0
    )
    assert "2026-11" in capsys.readouterr().out
    assert (
        main(
            ["--config", str(ROOT / "config.example.toml"), "usage", "--data", str(tmp_path / "x")]
        )
        == 2
    )
