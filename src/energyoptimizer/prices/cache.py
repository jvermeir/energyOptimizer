"""Small JSON file cache for complete days of Frank Energie prices.

A published day never changes, so complete days are cached for good; partial days are not cached.
Components are stored independent of the config, so changing the tariff needs no cache reset.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from .models import PricePoint

DEFAULT_CACHE_DIR = Path(".cache/prices")
# 23 and 25 hour days occur around daylight saving changes.
MIN_POINTS_COMPLETE_DAY = 23


class PriceCache:
    def __init__(self, directory: Path = DEFAULT_CACHE_DIR):
        self._dir = directory

    def _path(self, source: str, day: date) -> Path:
        return self._dir / f"{source}-{day.isoformat()}.json"

    def load(self, source: str, day: date) -> list[PricePoint] | None:
        path = self._path(source, day)
        try:
            rows = json.loads(path.read_text())
            return [
                PricePoint(
                    datetime.fromisoformat(r["start"]),
                    datetime.fromisoformat(r["end"]),
                    r["market"],
                    r["buy"],
                    source,
                )
                for r in rows
            ]
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)  # corrupt entry, refetch
            return None

    def store(self, source: str, day: date, points: list[PricePoint]) -> None:
        if len(points) < MIN_POINTS_COMPLETE_DAY:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "start": p.start.isoformat(),
                "end": p.end.isoformat(),
                "market": p.market,
                "buy": p.buy,
            }
            for p in points
        ]
        self._path(source, day).write_text(json.dumps(rows))
