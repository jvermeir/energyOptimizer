"""Price data types shared by all price sources."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..config import Tariff


class PriceSourceError(RuntimeError):
    """Raised when a price source cannot be reached or returns unusable data."""


@dataclass(frozen=True)
class PricePoint:
    """Price for one interval. start/end are timezone-aware (UTC).

    market: wholesale price in EUR/kWh excl. VAT.
    buy: all-in price for buying from the grid in EUR/kWh incl. VAT, markup and energy tax.
    """

    start: datetime
    end: datetime
    market: float
    buy: float
    source: str

    def sell(self, tariff: Tariff) -> float:
        """Feed-in value in EUR/kWh incl. VAT: market price minus the supplier fee."""
        return (self.market - tariff.feed_in_fee) * (1 + tariff.vat)

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)
