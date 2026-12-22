"""Calibration: compare measured inverter yield (E-total readings) with the modelled yield."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..history import Reading
from .models import SolarPoint

MIN_COVERAGE = 0.98  # share of the period that must have weather data
MIN_MODELLED_KWH = 1.0  # shorter/darker periods give a meaningless ratio
RELIABLE_DAYS = 14


@dataclass(frozen=True)
class Period:
    array: str
    start: datetime
    end: datetime
    measured_kwh: float
    modelled_kwh: float
    coverage: float
    problem: str | None  # why the period is not used, if so

    @property
    def ratio(self) -> float | None:
        return self.measured_kwh / self.modelled_kwh if self.modelled_kwh > 0 else None

    @property
    def days(self) -> float:
        return (self.end - self.start).total_seconds() / 86400


@dataclass(frozen=True)
class ArrayCalibration:
    array: str
    periods: tuple[Period, ...]

    @property
    def used(self) -> list[Period]:
        return [p for p in self.periods if p.problem is None]

    @property
    def factor(self) -> float | None:
        used = self.used
        modelled = sum(p.modelled_kwh for p in used)
        return sum(p.measured_kwh for p in used) / modelled if modelled > 0 else None

    @property
    def days(self) -> float:
        return sum(p.days for p in self.used)

    @property
    def mean_abs_error(self) -> float | None:
        """Mean absolute error of the modelled yield per used period, as a fraction of measured."""
        errors = [
            abs(p.modelled_kwh - p.measured_kwh) / p.measured_kwh
            for p in self.used
            if p.measured_kwh > 0
        ]
        return sum(errors) / len(errors) if errors else None

    @property
    def reliable(self) -> bool:
        return self.days >= RELIABLE_DAYS


def modelled_between(
    points: list[SolarPoint], start: datetime, end: datetime
) -> tuple[float, float]:
    """Modelled kWh in [start, end), partial overlaps weighted, and the covered fraction."""
    kwh = covered = 0.0
    for p in points:
        overlap = (min(p.end, end) - max(p.start, start)).total_seconds()
        if overlap <= 0:
            continue
        duration = (p.end - p.start).total_seconds()
        kwh += p.kwh * overlap / duration
        covered += overlap
    total = (end - start).total_seconds()
    return kwh, covered / total if total > 0 else 0.0


def calibrate_array(
    array: str, readings: list[Reading], modelled: list[SolarPoint]
) -> ArrayCalibration:
    ordered = sorted((r for r in readings if r.array == array), key=lambda r: r.taken_at)
    periods = []
    for a, b in zip(ordered, ordered[1:], strict=False):
        measured = b.e_total_kwh - a.e_total_kwh
        model_kwh, coverage = modelled_between(modelled, a.taken_at, b.taken_at)
        problem = None
        if measured < 0:
            problem = "E-total went down (reading error or inverter reset)"
        elif coverage < MIN_COVERAGE:
            problem = f"weather data covers only {coverage:.0%} (archive lags a few days)"
        elif model_kwh < MIN_MODELLED_KWH:
            problem = "modelled yield too small for a ratio"
        periods.append(
            Period(array, a.taken_at, b.taken_at, measured, model_kwh, coverage, problem)
        )
    return ArrayCalibration(array, tuple(periods))
