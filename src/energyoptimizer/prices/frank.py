"""Frank Energie GraphQL price client (unofficial API, schema verified December 2026)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import httpx

from .models import PricePoint, PriceSourceError

URL = "https://frank-graphql-prod.graphcdn.app/"
QUERY = """
query MarketPrices($date: String!) {
  marketPrices(date: $date) {
    electricityPrices {
      from till marketPrice marketPriceTax sourcingMarkupPrice energyTaxPrice
    }
  }
}
"""
# The API answers a not yet published day with an error that mentions this text.
_NOT_PUBLISHED = "No marketprices found"


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def parse_prices(payload: dict) -> list[PricePoint]:
    """Turn a GraphQL response into price points. An unpublished day yields an empty list."""
    errors = payload.get("errors")
    data = payload.get("data")
    if errors and not data:
        if any(_NOT_PUBLISHED in str(e.get("message", "")) for e in errors):
            return []
        raise PriceSourceError(f"Frank Energie API error: {errors}")
    try:
        rows = data["marketPrices"]["electricityPrices"]
        return [
            PricePoint(
                start=_parse_time(r["from"]),
                end=_parse_time(r["till"]),
                market=r["marketPrice"],
                buy=(
                    r["marketPrice"]
                    + r["marketPriceTax"]
                    + r["sourcingMarkupPrice"]
                    + r["energyTaxPrice"]
                ),
                source="frank",
            )
            for r in rows
        ]
    except (KeyError, TypeError) as exc:
        raise PriceSourceError(f"unexpected Frank Energie response: {exc!r}") from exc


class FrankEnergieClient:
    def __init__(self, client: httpx.Client | None = None, timeout: float = 20.0):
        self._client = client or httpx.Client(timeout=timeout)

    def fetch_day(self, day: date) -> list[PricePoint]:
        """Prices for one local (Europe/Amsterdam) day; empty when not published yet."""
        try:
            response = self._client.post(
                URL, json={"query": QUERY, "variables": {"date": day.isoformat()}}
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PriceSourceError(f"Frank Energie request failed: {exc}") from exc
        return parse_prices(payload)
