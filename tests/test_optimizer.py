from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from energyoptimizer.appliances.profile import parse_profile
from energyoptimizer.cli import fmt_delay, show_plan
from energyoptimizer.config import load_config
from energyoptimizer.optimizer import floor_to_slot, next_occurrence, plan
from energyoptimizer.prices import PricePoint
from energyoptimizer.solar import SolarPoint

ROOT = Path(__file__).resolve().parent.parent
CONFIG = load_config(ROOT / "config.example.toml")
TARIFF = CONFIG.tariff
TZ = ZoneInfo("Europe/Amsterdam")
T0 = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)  # 01:00 local
HOUR = timedelta(hours=1)


def profile(power, **extra):
    return parse_profile({"name": "p", "interval_minutes": 15, "power_w": power} | extra)


def hourly_prices(buy_by_hour, hours=48, market=0.10):
    """buy price per hour index (callable or dict); market price constant."""
    points = []
    for h in range(hours):
        buy = buy_by_hour(h) if callable(buy_by_hour) else buy_by_hour
        points.append(PricePoint(T0 + h * HOUR, T0 + (h + 1) * HOUR, market, buy, "test"))
    return points


def sun(kw_by_hour, hours=48):
    """15-minute solar points with constant kW per hour index."""
    points = []
    for q in range(hours * 4):
        start = T0 + q * timedelta(minutes=15)
        kw = kw_by_hour(q // 4)
        points.append(SolarPoint(start, start + timedelta(minutes=15), kw, kw * 0.25))
    return points


def run(prof, prices, solar=(), now=T0, horizon=24, **kw):
    return plan(prof, prices, list(solar), TARIFF, now, horizon, TZ, **kw)


def test_cost_arithmetic_grid_only():
    # 1 kW for 4 slots = 1 kWh at 0.30 EUR/kWh
    best = run(profile([1000] * 4), hourly_prices(0.30))[0]
    assert best.energy_kwh == pytest.approx(1.0)
    assert best.cost_eur == pytest.approx(0.30)
    assert best.solar_share == 0
    assert best.avg_buy_price == pytest.approx(0.30)


def test_cost_arithmetic_with_solar():
    # appliance 1 kW, solar 0.6 kW: 0.6 kWh from solar valued at sell, 0.4 kWh from the grid
    best = run(profile([1000] * 4), hourly_prices(0.30), sun(lambda h: 0.6))[0]
    sell = (0.10 - TARIFF.feed_in_fee) * (1 + TARIFF.vat)
    assert best.cost_eur == pytest.approx(0.6 * sell + 0.4 * 0.30)
    assert best.solar_share == pytest.approx(0.6)


def test_base_load_reduces_available_solar():
    # appliance 1 kW, solar 0.6 kW, base load 400 W: only 0.2 kW of solar is left for the run
    best = run(profile([1000] * 4), hourly_prices(0.30), sun(lambda h: 0.6), base_load_w=400)[0]
    sell = (0.10 - TARIFF.feed_in_fee) * (1 + TARIFF.vat)
    assert best.cost_eur == pytest.approx(0.2 * sell + 0.8 * 0.30)
    # a base load above the solar power leaves nothing
    none_left = run(profile([1000] * 4), hourly_prices(0.30), sun(lambda h: 0.6), base_load_w=900)[
        0
    ]
    assert none_left.solar_share == 0
    assert none_left.cost_eur == pytest.approx(0.30)


def test_flat_prices_prefer_start_now():
    ranked = run(profile([1000] * 4), hourly_prices(0.30))
    assert ranked[0].delay == timedelta(0)


def test_picks_cheap_hours():
    # hours 5-7 after T0 are cheap
    prices = hourly_prices(lambda h: 0.10 if 5 <= h < 8 else 0.30)
    best = run(profile([1000] * 12), prices)[0]  # 3 h run
    assert best.delay == timedelta(hours=5)
    assert best.cost_eur == pytest.approx(0.30)


def test_picks_sunny_slot():
    best = run(profile([800] * 8), hourly_prices(0.30), sun(lambda h: 1.0 if 10 <= h < 14 else 0))[
        0
    ]
    assert 10 <= best.delay.total_seconds() / 3600 <= 12
    assert best.solar_share == pytest.approx(1.0)


def test_start_granularity_is_respected():
    ranked = run(profile([1000] * 4, start_granularity_minutes=60), hourly_prices(0.30))
    assert all(c.delay % HOUR == timedelta(0) for c in ranked)
    ranked = run(profile([1000] * 4, start_granularity_minutes=15), hourly_prices(0.30))
    assert any(c.delay % HOUR for c in ranked)


def test_window_is_respected():
    prof = profile([1000] * 8, window_start="08:00", window_end="18:00")
    ranked = run(prof, hourly_prices(0.30))
    assert ranked
    for c in ranked:
        local = c.start.astimezone(TZ)
        assert time(8, 0) <= local.time() <= time(16, 0)


def test_ready_by_limits_latest_start():
    ready = T0 + timedelta(hours=6)
    ranked = run(profile([1000] * 8), hourly_prices(0.30), ready_by=ready)  # 2 h run
    assert max(c.start for c in ranked) + timedelta(hours=2) <= ready
    assert max(c.delay for c in ranked) == timedelta(hours=4)


def test_candidates_without_full_price_coverage_are_skipped():
    prices = hourly_prices(0.30, hours=6)  # prices known for 6 h only
    ranked = run(profile([1000] * 8), prices)  # 2 h run: last start at +4 h
    assert max(c.delay for c in ranked) == timedelta(hours=4)
    assert run(profile([1000] * 8), hourly_prices(0.30, hours=1)) == []


def test_horizon_limits_delay():
    ranked = run(profile([1000] * 4), hourly_prices(0.30), horizon=3)
    assert max(c.delay for c in ranked) == timedelta(hours=3)


def test_energy_tax_sensitivity_raises_grid_cost_only():
    prof = profile([1000] * 4)
    base = run(prof, hourly_prices(0.30))[0]
    taxed = run(prof, hourly_prices(0.30), extra_energy_tax=0.03)[0]
    assert taxed.cost_eur - base.cost_eur == pytest.approx(1.0 * 0.03 * (1 + TARIFF.vat))
    # fully solar-covered run is unaffected by the grid tax
    s = sun(lambda h: 5.0)
    assert run(prof, hourly_prices(0.30), s)[0].cost_eur == pytest.approx(
        run(prof, hourly_prices(0.30), s, extra_energy_tax=0.03)[0].cost_eur
    )


def test_floor_to_slot_and_next_occurrence():
    assert floor_to_slot(datetime(2026, 12, 20, 14, 37, tzinfo=UTC)) == datetime(
        2026, 12, 20, 14, 30, tzinfo=UTC
    )
    now = datetime(2026, 12, 20, 22, 0, tzinfo=TZ)
    assert next_occurrence(now, time(7, 0)) == datetime(2026, 12, 21, 7, 0, tzinfo=TZ)
    assert next_occurrence(now, time(23, 0)) == datetime(2026, 12, 20, 23, 0, tzinfo=TZ)


def test_fmt_delay():
    assert fmt_delay(timedelta(0)) == "now"
    assert fmt_delay(timedelta(hours=5)) == "5 h"
    assert fmt_delay(timedelta(hours=2, minutes=15)) == "2 h 15 min"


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


def test_show_plan_output(capsys):
    prices = hourly_prices(lambda h: 0.10 if 5 <= h < 9 else 0.30)
    prof = profile([1000] * 12)
    code = show_plan(CONFIG, prof, StubPrices(prices), StubSolar([]), T0, None, 3)
    out = capsys.readouterr().out
    assert code == 0
    assert "Best: start in 5 h" in out
    assert "vs start now" in out
    assert "<- start now" in out
    assert "energy tax" in out


def test_show_plan_without_prices_fails(capsys):
    code = show_plan(CONFIG, profile([1000] * 4), StubPrices([]), StubSolar([]), T0, None, 3)
    assert code == 1
    assert "no feasible start" in capsys.readouterr().out
