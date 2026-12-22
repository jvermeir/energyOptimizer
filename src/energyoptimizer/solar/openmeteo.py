"""Open-Meteo client: global tilted irradiance and temperature (free, no API key).

Open-Meteo labels radiation values with the END of the averaging interval (mean of the preceding
15 minutes / hour), so a value stamped 12:15 covers 12:00-12:15. Its azimuth convention is
0 = south, -90 = east, +90 = west; the config uses compass degrees (180 = south).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx

from .models import IrradiancePoint, SolarSourceError

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
VARIABLES = "global_tilted_irradiance,temperature_2m"


def compass_to_open_meteo(azimuth: float) -> float:
    """Compass azimuth (0 = north, 180 = south) to Open-Meteo (0 = south, east negative)."""
    return azimuth - 180


def parse_series(payload: dict, suffix: str = "") -> list[IrradiancePoint]:
    """Parse a `minutely_15` or `hourly` block; rows with missing values are skipped.

    suffix: "_<model>" for the per-model variables of a multi-model request.
    """
    try:
        if "minutely_15" in payload:
            block, step = payload["minutely_15"], timedelta(minutes=15)
        else:
            block, step = payload["hourly"], timedelta(hours=1)
        points = []
        for stamp, gti, temp in zip(
            block["time"],
            block[f"global_tilted_irradiance{suffix}"],
            block[f"temperature_2m{suffix}"],
            strict=True,
        ):
            if gti is None or temp is None:
                continue
            end = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
            points.append(IrradiancePoint(end - step, end, max(gti, 0.0), temp))
        return points
    except (KeyError, TypeError, ValueError) as exc:
        raise SolarSourceError(f"unexpected Open-Meteo response: {exc!r}") from exc


def parse_models(payload: dict, models: list[str]) -> dict[str, list[IrradiancePoint]]:
    """Per-model series of a multi-model response; models without any data are dropped."""
    block = payload.get("minutely_15") or payload.get("hourly") or {}
    result = {}
    for model in models:
        if f"global_tilted_irradiance_{model}" not in block:
            continue
        series = parse_series(payload, f"_{model}")
        if series:
            result[model] = series
    return result


class OpenMeteoClient:
    def __init__(self, client: httpx.Client | None = None, timeout: float = 30.0):
        self._client = client or httpx.Client(timeout=timeout)

    def _get_payload(self, url: str, params: dict) -> dict:
        try:
            response = self._client.get(url, params=params)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SolarSourceError(f"Open-Meteo request failed: {exc}") from exc
        if payload.get("error"):
            raise SolarSourceError(f"Open-Meteo error: {payload.get('reason')}")
        return payload

    def _get(self, url: str, params: dict) -> list[IrradiancePoint]:
        return parse_series(self._get_payload(url, params))

    def _base(self, lat: float, lon: float, tilt: float, azimuth: float) -> dict:
        return {
            "latitude": lat,
            "longitude": lon,
            "tilt": tilt,
            "azimuth": compass_to_open_meteo(azimuth),
            "timezone": "UTC",
        }

    def fetch_forecast(
        self, lat: float, lon: float, tilt: float, azimuth: float, days: int = 2
    ) -> list[IrradiancePoint]:
        """15-minute forecast from today 00:00 UTC for `days` days."""
        params = self._base(lat, lon, tilt, azimuth)
        params |= {"minutely_15": VARIABLES, "forecast_days": days}
        return self._get(FORECAST_URL, params)

    def fetch_forecast_models(
        self, lat: float, lon: float, tilt: float, azimuth: float, models: list[str], days: int = 2
    ) -> dict[str, list[IrradiancePoint]]:
        """15-minute forecast of several weather models in one request."""
        params = self._base(lat, lon, tilt, azimuth)
        params |= {"minutely_15": VARIABLES, "forecast_days": days, "models": ",".join(models)}
        payload = self._get_payload(FORECAST_URL, params)
        return parse_models(payload, models)

    def fetch_archive(
        self, lat: float, lon: float, tilt: float, azimuth: float, start: date, end: date
    ) -> list[IrradiancePoint]:
        """Hourly historical (reanalysis) data."""
        params = self._base(lat, lon, tilt, azimuth)
        params |= {
            "hourly": VARIABLES,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        return self._get(ARCHIVE_URL, params)
