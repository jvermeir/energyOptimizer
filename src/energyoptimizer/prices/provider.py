"""Combine price sources: Frank Energie first, Energy-Charts as fallback for missing days."""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from ..config import Config
from .cache import PriceCache
from .energycharts import EnergyChartsClient
from .frank import FrankEnergieClient
from .models import PricePoint, PriceSourceError


class PriceProvider:
    def __init__(
        self,
        config: Config,
        frank: FrankEnergieClient | None = None,
        energy_charts: EnergyChartsClient | None = None,
        cache: PriceCache | None = None,
    ):
        self._config = config
        self._frank = frank or FrankEnergieClient()
        self._ec = energy_charts or EnergyChartsClient(config.tariff)
        self._cache = cache or PriceCache()
        self._tz = ZoneInfo(config.timezone)

    def _frank_day(self, day: date) -> list[PricePoint]:
        cached = self._cache.load("frank", day)
        if cached is not None:
            return cached
        points = self._frank.fetch_day(day)
        self._cache.store("frank", day, points)
        return points

    def get_prices(self, start: date, end: date) -> list[PricePoint]:
        """Prices for local days start..end inclusive, sorted by time; days nobody publishes yet
        are missing from the result."""
        points: list[PricePoint] = []
        missing: list[date] = []
        frank_error: PriceSourceError | None = None
        day = start
        while day <= end:
            try:
                day_points = self._frank_day(day)
            except PriceSourceError as exc:
                frank_error, day_points = exc, []
            if day_points:
                points.extend(day_points)
            else:
                missing.append(day)
            day += timedelta(days=1)

        if missing:
            try:
                fallback = self._ec.fetch_range(missing[0], missing[-1] + timedelta(days=1))
            except PriceSourceError:
                if frank_error and not points:
                    raise
                fallback = []
            wanted = set(missing)
            points.extend(p for p in fallback if p.start.astimezone(self._tz).date() in wanted)
        return sorted(points, key=lambda p: p.start)
