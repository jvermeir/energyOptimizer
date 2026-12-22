"""Energy-Charts (Fraunhofer ISE) day-ahead price client: wholesale fallback, no API key.

Only the wholesale price is available, so markup, energy tax and VAT come from the config.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx

from ..config import Tariff
from .models import PricePoint, PriceSourceError

URL = "https://api.energy-charts.info/price"
INTERVAL = timedelta(minutes=15)


def parse_prices(payload: dict, tariff: Tariff) -> list[PricePoint]:
    """Convert EUR/MWh series (null = not available) to price points of 15 minutes."""
    try:
        stamps, prices = payload["unix_seconds"], payload["price"]
        if payload.get("unit") != "EUR / MWh":
            raise PriceSourceError(f"unexpected unit: {payload.get('unit')!r}")
        points = []
        for ts, price in zip(stamps, prices, strict=True):
            if price is None:
                continue
            start = datetime.fromtimestamp(ts, UTC)
            market = price / 1000
            buy = (market + tariff.sourcing_markup + tariff.energy_tax) * (1 + tariff.vat)
            points.append(PricePoint(start, start + INTERVAL, market, buy, "energy-charts"))
        return points
    except (KeyError, TypeError, ValueError) as exc:
        raise PriceSourceError(f"unexpected Energy-Charts response: {exc!r}") from exc


class EnergyChartsClient:
    def __init__(self, tariff: Tariff, client: httpx.Client | None = None, timeout: float = 20.0):
        self._tariff = tariff
        self._client = client or httpx.Client(timeout=timeout)

    def fetch_range(self, start: date, end: date) -> list[PricePoint]:
        try:
            response = self._client.get(
                URL, params={"bzn": "NL", "start": start.isoformat(), "end": end.isoformat()}
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PriceSourceError(f"Energy-Charts request failed: {exc}") from exc
        return parse_prices(payload, self._tariff)
