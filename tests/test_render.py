import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from energyoptimizer import cli
from energyoptimizer.config import load_config
from energyoptimizer.prices import PricePoint
from energyoptimizer.render import RESET, timeline, use_color
from energyoptimizer.solar import SolarPoint

ROOT = Path(__file__).resolve().parent.parent
CONFIG = load_config(ROOT / "config.example.toml")
TZ = ZoneInfo("Europe/Amsterdam")
T0 = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)  # 01:00 local
HOUR = timedelta(hours=1)


def prices(buy_by_hour, hours=24):
    return [
        PricePoint(T0 + h * HOUR, T0 + (h + 1) * HOUR, 0.1, buy_by_hour(h), "test")
        for h in range(hours)
    ]


def sun(kw_by_hour, hours=24):
    return [
        SolarPoint(T0 + h * HOUR, T0 + (h + 1) * HOUR, kw_by_hour(h), kw_by_hour(h))
        for h in range(hours)
    ]


def test_timeline_marks_only_the_run_hours():
    run = (T0 + 3 * HOUR, T0 + 5 * HOUR)
    lines = timeline(prices(lambda h: 0.2 + h / 100), sun(lambda h: 0), TZ, T0, T0 + 8 * HOUR, run)
    rows = lines[1:]
    assert len(rows) == 8
    assert [r.startswith(">") for r in rows] == [False] * 3 + [True] * 2 + [False] * 3


def test_timeline_bars_scale_with_price_and_sun():
    lines = timeline(
        prices(lambda h: 0.20 if h == 0 else 0.40),
        sun(lambda h: 0 if h == 0 else 2.0),
        TZ,
        T0,
        T0 + 2 * HOUR,
    )
    cheap, dear = lines[1], lines[2]
    assert cheap.count("#") == 1  # cheapest hour, no solar
    assert dear.count("#") == 20 + 20  # dearest hour + sunniest hour
    assert "0.200" in cheap and "0.400" in dear


def test_timeline_flat_prices_and_empty_range():
    lines = timeline(prices(lambda h: 0.3), sun(lambda h: 0), TZ, T0, T0 + 2 * HOUR)
    assert len(lines) == 3
    assert timeline([], [], TZ, T0, T0 + 2 * HOUR) == []


def test_timeline_color_only_when_requested():
    args = (prices(lambda h: 0.2 + h / 10), sun(lambda h: 1.0), TZ, T0, T0 + 4 * HOUR)
    assert "\033[" not in "\n".join(timeline(*args))
    colored = "\n".join(timeline(*args, color=True))
    assert "\033[32m" in colored and "\033[31m" in colored and RESET in colored


def test_use_color_respects_tty_and_no_color(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    assert use_color(Tty())
    assert not use_color(io.StringIO())
    monkeypatch.setenv("NO_COLOR", "1")
    assert not use_color(Tty())


class StubPrices:
    def __init__(self, points):
        self.points = points

    def get_prices(self, start, end):
        return self.points


class StubSolar:
    def __init__(self, points):
        self.points = points

    def forecast(self, days=2):
        return self.points

    def forecast_scenarios(self, days=2):
        return {"low": self.points, "median": self.points, "high": self.points}


def stub_cli(monkeypatch):
    monkeypatch.setattr(cli, "PriceProvider", lambda config: StubPrices(prices(lambda h: 0.30, 48)))
    monkeypatch.setattr(cli, "SolarForecaster", lambda config: StubSolar(sun(lambda h: 0, 48)))


def base_args(*extra):
    return [
        "--config",
        str(ROOT / "config.example.toml"),
        "--profiles",
        str(ROOT / "profiles"),
        *extra,
    ]


def test_plan_prints_start_delay_hint_and_timeline(monkeypatch, capsys):
    # cheap hours 5-8 after T0 -> best start with delay of several hours
    cheap = prices(lambda h: 0.10 if 5 <= h < 9 else 0.30, 48)
    monkeypatch.setattr(cli, "PriceProvider", lambda config: StubPrices(cheap))
    monkeypatch.setattr(cli, "SolarForecaster", lambda config: StubSolar([]))
    now = "2026-12-20T01:00"
    code = cli.main(base_args("plan", "dishwasher_eco", "--now", now, "--timeline"))
    out = capsys.readouterr().out
    assert code == 0
    assert "set the start delay to 5 h" in out
    assert "(> = the recommended run)" in out


def test_plan_start_now_hint(monkeypatch, capsys):
    stub_cli(monkeypatch)
    assert cli.main(base_args("plan", "dishwasher_eco", "--now", "2026-12-20T01:00")) == 0
    assert "-> Start now" in capsys.readouterr().out


def test_plan_all_runs_every_appliance(monkeypatch, capsys):
    stub_cli(monkeypatch)
    assert cli.main(base_args("plan", "all", "--now", "2026-12-20T09:00")) == 0
    out = capsys.readouterr().out
    assert "dishwasher_eco:" in out and "washing_machine_low_temp:" in out


def test_plan_unknown_appliance(monkeypatch, capsys):
    stub_cli(monkeypatch)
    assert cli.main(base_args("plan", "toaster")) == 2
    assert "available" in capsys.readouterr().err
