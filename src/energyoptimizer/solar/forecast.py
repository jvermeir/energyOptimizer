"""Expected production of the installation from the weather source."""

from __future__ import annotations

import statistics
from datetime import date

from ..config import Config
from .model import pv_power_kw
from .models import IrradiancePoint, SolarPoint, SolarSourceError
from .openmeteo import OpenMeteoClient


class SolarForecaster:
    def __init__(self, config: Config, client: OpenMeteoClient | None = None):
        self._config = config
        self._client = client or OpenMeteoClient()

    def _array_points(
        self, array, series: list[IrradiancePoint], factor: float
    ) -> list[SolarPoint]:
        loss = self._config.system_loss
        max_ac_kw = array.inverter_ac_w / 1000 if array.inverter_ac_w else None
        points = []
        for p in series:
            kw = pv_power_kw(array.kwp, p.gti_wm2, p.temp_c, loss, max_ac_kw, factor)
            hours = (p.end - p.start).total_seconds() / 3600
            points.append(SolarPoint(p.start, p.end, kw, kw * hours))
        return points

    def _per_array(self, fetch, apply_correction: bool) -> dict[str, list[SolarPoint]]:
        """Production per array, clipped at its inverter; equal orientations share a request."""
        loc = self._config.location
        series_cache: dict[tuple[float, float], list[IrradiancePoint]] = {}
        result: dict[str, list[SolarPoint]] = {}
        for array in self._config.arrays:
            key = (array.tilt, array.azimuth)
            if key not in series_cache:
                series_cache[key] = fetch(loc.latitude, loc.longitude, array.tilt, array.azimuth)
            factor = array.correction_factor if apply_correction else 1.0
            points = self._array_points(array, series_cache[key], factor)
            result[array.name] = points
        return result

    def _sum(self, per_array: dict[str, list[SolarPoint]]) -> list[SolarPoint]:
        totals: dict[tuple, SolarPoint] = {}
        for points in per_array.values():
            for p in points:
                prev = totals.get((p.start, p.end))
                kw = p.kw + (prev.kw if prev else 0.0)
                totals[(p.start, p.end)] = SolarPoint(
                    p.start, p.end, kw, kw * (p.end - p.start).total_seconds() / 3600
                )
        if not totals:
            raise SolarSourceError("weather source returned no data")
        return sorted(totals.values(), key=lambda p: p.start)

    def forecast(self, days: int = 2) -> list[SolarPoint]:
        """Central forecast: the per-slot median over the configured weather models."""
        return self.forecast_scenarios(days)["median"]

    def forecast_scenarios(self, days: int = 2) -> dict[str, list[SolarPoint]]:
        """Low / median / high production per slot over the configured weather models.

        low and high are the lowest and highest model in each slot (models disagree most on
        clouds). Models without data for a slot are skipped there. Without configured models a
        single best_match forecast is returned for all three scenarios.
        """
        models = list(self._config.solar_models)
        if not models:
            single = self._sum(
                self._per_array(
                    lambda *a: self._client.fetch_forecast(*a, days=days), apply_correction=True
                )
            )
            return {"low": single, "median": single, "high": single}

        loc = self._config.location
        fetched: dict[tuple[float, float], dict[str, list[IrradiancePoint]]] = {}
        per_model: dict[str, dict[str, list[SolarPoint]]] = {}
        for array in self._config.arrays:
            key = (array.tilt, array.azimuth)
            if key not in fetched:
                fetched[key] = self._client.fetch_forecast_models(
                    loc.latitude, loc.longitude, array.tilt, array.azimuth, models, days=days
                )
            for model, series in fetched[key].items():
                per_model.setdefault(model, {})[array.name] = self._array_points(
                    array, series, array.correction_factor
                )
        if not per_model:
            raise SolarSourceError("none of the weather models returned data")

        by_slot: dict[tuple, list[float]] = {}
        for arrays in per_model.values():
            for p in self._sum(arrays):
                by_slot.setdefault((p.start, p.end), []).append(p.kw)
        scenarios: dict[str, list[SolarPoint]] = {"low": [], "median": [], "high": []}
        for (start, end), values in sorted(by_slot.items()):
            hours = (end - start).total_seconds() / 3600
            for name, kw in (
                ("low", min(values)),
                ("median", statistics.median(values)),
                ("high", max(values)),
            ):
                scenarios[name].append(SolarPoint(start, end, kw, kw * hours))
        return scenarios

    def historical(self, start: date, end: date, apply_correction: bool = True) -> list[SolarPoint]:
        fetch = lambda *a: self._client.fetch_archive(*a, start=start, end=end)  # noqa: E731
        return self._sum(self._per_array(fetch, apply_correction))

    def historical_by_array(self, start: date, end: date) -> dict[str, list[SolarPoint]]:
        """Uncorrected modelled production per array, the basis for calibration."""
        fetch = lambda *a: self._client.fetch_archive(*a, start=start, end=end)  # noqa: E731
        return self._per_array(fetch, apply_correction=False)
