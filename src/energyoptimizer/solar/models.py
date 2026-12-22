"""Solar data types."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


class SolarSourceError(RuntimeError):
    """Raised when the weather source cannot be reached or returns unusable data."""


@dataclass(frozen=True)
class IrradiancePoint:
    """Irradiance on a tilted plane for one interval (start/end timezone-aware, UTC)."""

    start: datetime
    end: datetime
    gti_wm2: float  # mean global tilted irradiance over the interval
    temp_c: float  # ambient temperature


@dataclass(frozen=True)
class SolarPoint:
    """Expected PV production of the whole installation for one interval."""

    start: datetime
    end: datetime
    kw: float  # mean AC power
    kwh: float
