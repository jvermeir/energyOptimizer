import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from energyoptimizer.config import load_config
from energyoptimizer.prices import PriceProvider, PriceSourceError, energycharts, frank
from energyoptimizer.prices.cache import PriceCache
from energyoptimizer.prices.energycharts import EnergyChartsClient
from energyoptimizer.prices.frank import FrankEnergieClient

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = load_config(ROOT / "config.example.toml")
FRANK_DAY = json.loads((FIXTURES / "frank_2026-12-19.json").read_text())
EC_RANGE = json.loads((FIXTURES / "energycharts_2026-12-19_20.json").read_text())
NOT_PUBLISHED = {
    "data": None,
    "errors": [{"message": "No marketprices found for segment ELECTRICITY"}],
}


def frank_client(handler) -> FrankEnergieClient:
    return FrankEnergieClient(httpx.Client(transport=httpx.MockTransport(handler)))


def ec_client(handler) -> EnergyChartsClient:
    return EnergyChartsClient(CONFIG.tariff, httpx.Client(transport=httpx.MockTransport(handler)))


def test_parse_frank_day():
    points = frank.parse_prices(FRANK_DAY)
    assert len(points) == 24
    first = points[0]
    assert first.start.isoformat() == "2026-12-18T23:00:00+00:00"
    assert first.minutes == 60
    assert first.market == pytest.approx(0.10732)
    # market + market VAT + markup + energy tax, all components as published
    assert first.buy == pytest.approx(0.10732 + 0.02254 + 0.01815 + 0.11085)


def test_sell_price_follows_tariff():
    point = frank.parse_prices(FRANK_DAY)[0]
    # Frank pays market price plus 0.015 (negative fee), excl. VAT 21 %
    assert CONFIG.tariff.feed_in_fee == -0.015
    assert point.sell(CONFIG.tariff) == pytest.approx((0.10732 + 0.015) * 1.21)


def test_unpublished_day_is_empty():
    assert frank.parse_prices(NOT_PUBLISHED) == []


def test_other_api_error_raises():
    with pytest.raises(PriceSourceError):
        frank.parse_prices({"data": None, "errors": [{"message": "Graphql validation error"}]})


def test_unexpected_shape_raises():
    with pytest.raises(PriceSourceError):
        frank.parse_prices({"data": {"marketPrices": {}}})


def test_http_error_raises():
    client = frank_client(lambda request: httpx.Response(500))
    with pytest.raises(PriceSourceError):
        client.fetch_day(date(2026, 12, 19))


def test_frank_request_sends_date():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=FRANK_DAY)

    assert len(frank_client(handler).fetch_day(date(2026, 12, 19))) == 24
    assert seen["variables"] == {"date": "2026-12-19"}


def test_parse_energy_charts_skips_null_and_adds_tariff():
    points = energycharts.parse_prices(EC_RANGE, CONFIG.tariff)
    assert len(points) == 96  # the first 96 values of the fixture are null
    first = points[0]
    assert first.minutes == 15
    assert first.source == "energy-charts"
    t = CONFIG.tariff
    assert first.buy == pytest.approx((first.market + t.sourcing_markup + t.energy_tax) * 1.21)


def test_energy_charts_wrong_unit_raises():
    with pytest.raises(PriceSourceError):
        energycharts.parse_prices({**EC_RANGE, "unit": "EUR / kWh"}, CONFIG.tariff)


def test_cache_roundtrip_and_partial_days_not_stored(tmp_path):
    cache = PriceCache(tmp_path)
    points = frank.parse_prices(FRANK_DAY)
    day = date(2026, 12, 19)
    cache.store("frank", day, points[:5])
    assert cache.load("frank", day) is None
    cache.store("frank", day, points)
    assert cache.load("frank", day) == points


def test_provider_uses_cache_second_time(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json=FRANK_DAY)

    provider = PriceProvider(
        CONFIG,
        frank_client(handler),
        ec_client(lambda r: httpx.Response(500)),
        PriceCache(tmp_path),
    )
    day = date(2026, 12, 19)
    assert len(provider.get_prices(day, day)) == 24
    assert len(provider.get_prices(day, day)) == 24
    assert len(calls) == 1


def test_provider_falls_back_for_unpublished_day(tmp_path):
    def frank_handler(request):
        return httpx.Response(200, json=NOT_PUBLISHED)

    def ec_handler(request):
        return httpx.Response(200, json=EC_RANGE)

    provider = PriceProvider(
        CONFIG, frank_client(frank_handler), ec_client(ec_handler), PriceCache(tmp_path)
    )
    points = provider.get_prices(date(2026, 12, 20), date(2026, 12, 20))
    assert points and {p.source for p in points} == {"energy-charts"}
    assert all(p.start.date() >= date(2026, 12, 19) for p in points)
    assert points == sorted(points, key=lambda p: p.start)


def test_provider_fails_when_all_sources_down(tmp_path):
    down = lambda request: httpx.Response(503)  # noqa: E731
    provider = PriceProvider(CONFIG, frank_client(down), ec_client(down), PriceCache(tmp_path))
    with pytest.raises(PriceSourceError):
        provider.get_prices(date(2026, 12, 19), date(2026, 12, 19))
