"""Loader for Frank Energie usage downloads (CSV, one file per month, 15-minute or hourly rows).

Columns used: Datum, Van, Tot, "Verbruik in kWh" (import), "Teruglevering in kWh" (export) and
"Marktprijs (excl btw) in EUR/kWh". Numbers use decimal commas and thousands dots.
"""

from __future__ import annotations

import csv
import statistics
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Tariff
from .prices import PricePoint

DEFAULT_DATA_DIR = Path("data")
COL_DATE, COL_FROM, COL_TO = "Datum", "Van", "Tot"
COL_IMPORT = "Verbruik in kWh"
COL_EXPORT = "Teruglevering in kWh"
COL_MARKET = "Marktprijs (excl btw) in EUR/kWh"


class UsageError(ValueError):
    """Raised when a usage file is missing or does not have the expected format."""


@dataclass(frozen=True)
class UsageSlot:
    start: datetime  # UTC
    end: datetime  # UTC
    import_kwh: float
    export_kwh: float
    market: float  # wholesale price, EUR/kWh excl. VAT

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600


def _number(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def _clock(text: str) -> time:
    return time.fromisoformat(text[:5])


def parse_file(path: Path, tz: ZoneInfo, seen: set[datetime]) -> list[UsageSlot]:
    slots = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh, delimiter=";")
            missing = {COL_DATE, COL_FROM, COL_TO, COL_IMPORT, COL_EXPORT, COL_MARKET} - set(
                reader.fieldnames or []
            )
            if missing:
                raise UsageError(f"{path.name}: missing columns {sorted(missing)}")
            for line, row in enumerate(reader, start=2):
                try:
                    day = date.fromisoformat(row[COL_DATE])
                    begin, finish = _clock(row[COL_FROM]), _clock(row[COL_TO])
                    local = datetime.combine(day, begin, tzinfo=tz)
                    start = local.astimezone(UTC)
                    if start in seen:  # repeated hour when the clock goes back
                        start = local.replace(fold=1).astimezone(UTC)
                    minutes = (
                        finish.hour * 60 + finish.minute - begin.hour * 60 - begin.minute
                    ) % 1440
                    seen.add(start)
                    slots.append(
                        UsageSlot(
                            start,
                            start + timedelta(minutes=minutes or 1440),
                            _number(row[COL_IMPORT]),
                            _number(row[COL_EXPORT]),
                            _number(row[COL_MARKET]),
                        )
                    )
                except (ValueError, KeyError) as exc:
                    raise UsageError(f"{path.name} line {line}: {exc}") from exc
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc}") from exc
    return slots


def load_usage(directory: Path | str = DEFAULT_DATA_DIR, timezone: str = "Europe/Amsterdam"):
    """All slots of all CSV files in the directory, sorted by time."""
    directory = Path(directory)
    if not directory.is_dir():
        raise UsageError(f"data directory not found: {directory}")
    files = sorted(directory.glob("*.csv"))
    if not files:
        raise UsageError(f"no .csv files in {directory}")
    tz, seen = ZoneInfo(timezone), set()
    slots = [s for f in files for s in parse_file(f, tz, seen)]
    return sorted(slots, key=lambda s: s.start)


def to_price_points(slots: list[UsageSlot], tariff: Tariff) -> list[PricePoint]:
    """All-in buy price per slot: (market + markup + energy tax) incl. VAT, 2026 rates."""
    factor = 1 + tariff.vat
    return [
        PricePoint(
            s.start,
            s.end,
            s.market,
            (s.market + tariff.sourcing_markup + tariff.energy_tax) * factor,
            "usage-csv",
        )
        for s in slots
    ]


def base_load_w(slots: list[UsageSlot], tz: ZoneInfo, dark_before: int = 6, dark_from: int = 21):
    """Median import power in the dark hours (no solar): proxy for the always-on household load."""
    values = [
        s.import_kwh / s.hours * 1000
        for s in slots
        if (h := s.start.astimezone(tz).hour) < dark_before or h >= dark_from
    ]
    return statistics.median(values) if values else 0.0


@dataclass(frozen=True)
class MonthSummary:
    month: str
    import_kwh: float
    export_kwh: float
    peak_export_kw: float  # highest mean export power in one slot
    base_load_w: float


def monthly_summary(slots: list[UsageSlot], tz: ZoneInfo) -> list[MonthSummary]:
    by_month: dict[str, list[UsageSlot]] = {}
    for s in slots:
        by_month.setdefault(s.start.astimezone(tz).strftime("%Y-%m"), []).append(s)
    return [
        MonthSummary(
            month,
            sum(s.import_kwh for s in group),
            sum(s.export_kwh for s in group),
            max(s.export_kwh / s.hours for s in group),
            base_load_w(group, tz),
        )
        for month, group in sorted(by_month.items())
    ]
