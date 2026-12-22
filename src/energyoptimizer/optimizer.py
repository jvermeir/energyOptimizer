"""Start time optimizer: brute force over candidate starts on a 15-minute grid.

Cost of one run = sum over 15-minute slots of
    solar_used * sell_price + grid_used * buy_price
with solar_used = min(appliance energy, forecast solar energy) and grid_used the rest. Solar used by
the appliance is valued at the feed-in price it no longer earns. A constant household base load
(config) is subtracted from the forecast solar first.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .appliances import Profile
from .appliances.profile import GRID_MINUTES
from .config import Tariff
from .prices import PricePoint
from .solar import SolarPoint

SLOT = timedelta(minutes=GRID_MINUTES)


@dataclass(frozen=True)
class Candidate:
    start: datetime  # UTC
    delay: timedelta  # relative to the planning base (the "start delay" to set on the appliance)
    cost_eur: float  # incl. VAT
    energy_kwh: float
    solar_kwh: float  # part of the run covered by forecast solar
    avg_buy_price: float  # energy-weighted buy price of the run, EUR/kWh

    @property
    def solar_share(self) -> float:
        return self.solar_kwh / self.energy_kwh if self.energy_kwh else 0.0


def floor_to_slot(moment: datetime) -> datetime:
    moment = moment.astimezone(UTC)
    return moment.replace(
        minute=moment.minute - moment.minute % GRID_MINUTES, second=0, microsecond=0
    )


def _price_slots(prices: list[PricePoint]) -> dict[datetime, PricePoint]:
    slots: dict[datetime, PricePoint] = {}
    for p in prices:
        t = p.start
        while t < p.end:
            slots[t] = p
            t += SLOT
    return slots


def _solar_slots(solar: list[SolarPoint]) -> dict[datetime, float]:
    """Solar energy (kWh) per 15-minute slot; longer intervals are spread evenly."""
    slots: dict[datetime, float] = {}
    for p in solar:
        n = max(1, round((p.end - p.start) / SLOT))
        for i in range(n):
            slots[p.start + i * SLOT] = p.kwh / n
    return slots


def next_occurrence(local_now: datetime, at: time) -> datetime:
    """The next local moment with clock time `at`, strictly after `local_now`."""
    candidate = datetime.combine(local_now.date(), at, tzinfo=local_now.tzinfo)
    return candidate if candidate > local_now else candidate + timedelta(days=1)


def plan(
    profile: Profile,
    prices: list[PricePoint],
    solar: list[SolarPoint],
    tariff: Tariff,
    now: datetime,
    horizon_hours: int,
    tz: ZoneInfo,
    ready_by: datetime | None = None,
    extra_energy_tax: float = 0.0,
    base_load_w: float = 0.0,
) -> list[Candidate]:
    """All feasible candidates sorted by cost (earliest first on ties).

    now: planning moment; the base is the 15-minute slot containing it (delay 0 = start now).
    extra_energy_tax: EUR/kWh excl. VAT added to the buy price (sensitivity on the energy tax).
    base_load_w: household load that uses solar first; only the surplus is available to the run.
    """
    price_at = _price_slots(prices)
    solar_at = _solar_slots(solar)
    base = floor_to_slot(now)
    step = timedelta(minutes=profile.start_granularity_minutes)
    ready_utc = ready_by.astimezone(UTC) if ready_by else None
    buy_extra = extra_energy_tax * (1 + tariff.vat)
    slot_hours = GRID_MINUTES / 60
    base_kwh = base_load_w / 1000 * slot_hours

    candidates: list[Candidate] = []
    delay = timedelta(0)
    while delay <= timedelta(hours=horizon_hours):
        start = base + delay
        delay += step
        if ready_utc and start + profile.duration > ready_utc:
            break  # later starts end later still
        if not profile.fits_window(start.astimezone(tz)):
            continue
        cost = energy = solar_used = buy_weighted = 0.0
        feasible = True
        for i, watts in enumerate(profile.power_w):
            slot = start + i * SLOT
            point = price_at.get(slot)
            if point is None:
                feasible = False
                break
            kwh = watts / 1000 * slot_hours
            surplus = max(solar_at.get(slot, 0.0) - base_kwh, 0.0)
            from_solar = min(kwh, surplus)
            buy = point.buy + buy_extra
            cost += from_solar * point.sell(tariff) + (kwh - from_solar) * buy
            energy += kwh
            solar_used += from_solar
            buy_weighted += kwh * buy
        if feasible:
            candidates.append(
                Candidate(start, start - base, cost, energy, solar_used, buy_weighted / energy)
            )
    return sorted(candidates, key=lambda c: (round(c.cost_eur, 6), c.start))


@dataclass(frozen=True)
class ScenarioComparison:
    """The same candidates evaluated under several solar scenarios (e.g. low / median / high)."""

    ranked: dict[str, list[Candidate]]  # per scenario, cheapest first
    costs: dict[str, dict[datetime, float]]  # per scenario: start -> cost
    regret: dict[datetime, float]  # per start: worst extra cost vs the best start of a scenario
    robust_start: datetime | None  # start with the smallest worst-case regret

    def cost_range(self, start: datetime) -> tuple[float, float]:
        values = [c[start] for c in self.costs.values() if start in c]
        return min(values), max(values)


def compare_scenarios(
    profile: Profile,
    prices: list[PricePoint],
    scenarios: dict[str, list[SolarPoint]],
    tariff: Tariff,
    now: datetime,
    horizon_hours: int,
    tz: ZoneInfo,
    ready_by: datetime | None = None,
    base_load_w: float = 0.0,
) -> ScenarioComparison:
    ranked = {
        name: plan(
            profile,
            prices,
            solar,
            tariff,
            now,
            horizon_hours,
            tz,
            ready_by,
            base_load_w=base_load_w,
        )
        for name, solar in scenarios.items()
    }
    costs = {name: {c.start: c.cost_eur for c in cands} for name, cands in ranked.items()}
    common = set.intersection(*(set(c) for c in costs.values())) if costs else set()
    regret = {
        start: max(costs[name][start] - ranked[name][0].cost_eur for name in costs)
        for start in common
    }
    robust = min(regret, key=lambda st: (round(regret[st], 6), st)) if regret else None
    return ScenarioComparison(ranked, costs, regret, robust)
