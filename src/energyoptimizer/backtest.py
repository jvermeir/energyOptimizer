"""Backtest: replay the optimizer on past days with real prices and modelled solar.

Each day the appliance is planned at `plan_at` (local) with the information that would have been
available then: prices known until the end of today, or of tomorrow once past 13:00 (day-ahead
publication). Solar comes from the weather archive (reanalysis), i.e. a perfect forecast, so the
result is an upper bound for the solar part of the saving.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .appliances import Profile
from .config import Tariff
from .optimizer import plan
from .prices import PricePoint
from .solar import SolarPoint

PRICE_PUBLICATION = time(13, 0)


@dataclass(frozen=True)
class CycleResult:
    day: date
    baseline_cost: float  # start immediately at plan_at
    best_cost: float  # optimizer, prices and solar
    best_delay: timedelta
    price_only_cost: float  # start chosen on prices alone, cost evaluated with the real solar
    average_cost: float  # mean over all feasible start times (a start at a random time)

    @property
    def saving(self) -> float:
        return self.baseline_cost - self.best_cost

    @property
    def price_only_saving(self) -> float:
        return self.baseline_cost - self.price_only_cost


@dataclass(frozen=True)
class BacktestResult:
    cycles: list[CycleResult]
    skipped: int  # days without enough price or solar data


def _slice(items, starts, lo: datetime, hi: datetime):
    return items[bisect.bisect_left(starts, lo) : bisect.bisect_left(starts, hi)]


def run_backtest(
    profile: Profile,
    prices: list[PricePoint],
    solar: list[SolarPoint],
    tariff: Tariff,
    tz: ZoneInfo,
    horizon_hours: int,
    plan_at: time,
    first: date,
    last: date,
    base_load_w: float = 0.0,
) -> BacktestResult:
    price_starts = [p.start for p in prices]
    solar_starts = [s.start for s in solar]
    solar_end = max((s.end for s in solar), default=None)
    cycles: list[CycleResult] = []
    skipped = 0
    day = first
    while day <= last:
        now = datetime.combine(day, plan_at, tzinfo=tz)
        day += timedelta(days=1)
        known_days = 2 if plan_at >= PRICE_PUBLICATION else 1
        known_until = datetime.combine(now.date() + timedelta(days=known_days), time(0), tzinfo=tz)
        window_end = now + timedelta(hours=horizon_hours) + profile.duration + timedelta(hours=1)
        if solar_end is None or solar_end < min(window_end, known_until):
            skipped += 1
            continue
        day_prices = _slice(prices, price_starts, now - timedelta(hours=1), known_until)
        day_solar = _slice(solar, solar_starts, now - timedelta(hours=1), window_end)

        def planned(solar_series, now=now, day_prices=day_prices):
            return plan(
                profile,
                day_prices,
                solar_series,
                tariff,
                now,
                horizon_hours,
                tz,
                base_load_w=base_load_w,
            )

        ranked = planned(day_solar)
        baseline = next((c for c in ranked if not c.delay), None)
        if not ranked or baseline is None:
            skipped += 1
            continue
        price_best = planned([])[0]
        real_cost = {c.start: c.cost_eur for c in ranked}
        cycles.append(
            CycleResult(
                now.date(),
                baseline.cost_eur,
                ranked[0].cost_eur,
                ranked[0].delay,
                real_cost[price_best.start],
                sum(real_cost.values()) / len(real_cost),
            )
        )
    return BacktestResult(cycles, skipped)
