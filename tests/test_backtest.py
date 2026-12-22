from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from energyoptimizer.appliances.profile import parse_profile
from energyoptimizer.backtest import run_backtest
from energyoptimizer.config import load_config
from energyoptimizer.prices import PricePoint
from energyoptimizer.solar import SolarPoint

ROOT = Path(__file__).resolve().parent.parent
TARIFF = load_config(ROOT / "config.example.toml").tariff
TZ = ZoneInfo("Europe/Amsterdam")
START = datetime(2026, 3, 1, 0, 0, tzinfo=TZ).astimezone(UTC)
HOUR = timedelta(hours=1)
PROFILE = parse_profile(
    {"name": "p", "interval_minutes": 15, "power_w": [1000] * 8}
)  # 2 h at 1 kW = 2 kWh
DAYS = 6


def prices(buy_of_local_hour):
    points = []
    for h in range(DAYS * 24):
        t = START + h * HOUR
        buy = buy_of_local_hour(t.astimezone(TZ).hour)
        points.append(PricePoint(t, t + HOUR, 0.10, buy, "test"))
    return points


def sun(kw_of_local_hour):
    pts = []
    for h in range(DAYS * 24):
        t = START + h * HOUR
        kw = kw_of_local_hour(t.astimezone(TZ).hour)
        pts.append(SolarPoint(t, t + HOUR, kw, kw))
    return pts


def run(price_pts, solar_pts, plan_at=time(20, 0), base_load_w=0.0):
    return run_backtest(
        PROFILE, price_pts, solar_pts, TARIFF, TZ, 24, plan_at,
        date(2026, 3, 1), date(2026, 3, 3), base_load_w,
    )  # fmt: skip


def test_flat_prices_give_no_saving():
    result = run(prices(lambda h: 0.30), sun(lambda h: 0))
    assert len(result.cycles) == 3
    assert all(c.saving == pytest.approx(0) for c in result.cycles)
    assert all(c.baseline_cost == pytest.approx(c.average_cost) for c in result.cycles)


def test_cheap_night_hours_give_saving_and_split():
    # planned at 20:00, cheap 02:00-06:00 (0.10 vs 0.40), no solar
    result = run(prices(lambda h: 0.10 if 2 <= h < 6 else 0.40), sun(lambda h: 0))
    for c in result.cycles:
        assert c.baseline_cost == pytest.approx(0.8)  # 2 kWh at 0.40
        assert c.best_cost == pytest.approx(0.2)  # 2 kWh at 0.10
        assert c.saving == pytest.approx(0.6)
        assert c.price_only_saving == pytest.approx(c.saving)  # no solar, so all from prices
        assert c.baseline_cost > c.average_cost > c.best_cost
        assert 6 <= c.best_delay.total_seconds() / 3600 <= 8


def test_solar_adds_to_the_price_saving():
    flat = prices(lambda h: 0.30)
    result = run(flat, sun(lambda h: 3.0 if 10 <= h < 14 else 0))
    for c in result.cycles:
        assert c.price_only_saving == pytest.approx(0)  # flat prices: nothing to gain on price
        assert c.saving > 0.3  # but running on solar is cheaper than the grid
        assert c.best_cost < c.baseline_cost


def test_base_load_reduces_the_solar_saving():
    flat, sunny = prices(lambda h: 0.30), sun(lambda h: 2.5 if 10 <= h < 14 else 0)
    without = run(flat, sunny)
    with_load = run(flat, sunny, base_load_w=2000)
    assert sum(c.saving for c in with_load.cycles) < sum(c.saving for c in without.cycles)


def test_prices_for_tomorrow_only_known_after_publication():
    # planned at 10:00 the next day's prices are not yet known: only the rest of today
    cheap_tomorrow = prices(lambda h: 0.30)
    result = run(cheap_tomorrow, sun(lambda h: 0), plan_at=time(10, 0))
    for c in result.cycles:
        assert c.best_delay <= timedelta(
            hours=12
        )  # run must end before midnight (14 h left, 2 h run)


def test_days_without_data_are_skipped():
    result = run_backtest(
        PROFILE, prices(lambda h: 0.30), sun(lambda h: 0), TARIFF, TZ, 24, time(20, 0),
        date(2026, 3, 1), date(2026, 3, 12),
    )  # fmt: skip
    assert result.skipped > 0
    assert len(result.cycles) + result.skipped == 12
    assert (
        run_backtest(
            PROFILE, [], [], TARIFF, TZ, 24, time(20, 0), date(2026, 3, 1), date(2026, 3, 2)
        ).cycles
        == []
    )
