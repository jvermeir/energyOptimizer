"""Terminal rendering: an hourly timeline of buy price and solar with the chosen run marked."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import TextIO
from zoneinfo import ZoneInfo

from .prices import PricePoint
from .solar import SolarPoint

BAR_WIDTH = 20
GREEN, RED, YELLOW, BOLD, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[1m", "\033[0m"


def use_color(stream: TextIO) -> bool:
    """Color only on a terminal and when NO_COLOR is not set."""
    return stream.isatty() and "NO_COLOR" not in os.environ


def _paint(text: str, code: str, color: bool) -> str:
    return f"{code}{text}{RESET}" if color and text.strip() else text


def _bar(value: float, low: float, high: float) -> str:
    """Bar from 1 to BAR_WIDTH characters, proportional to (value - low) / (high - low)."""
    length = 1 + round((value - low) / (high - low) * (BAR_WIDTH - 1))
    return "#" * max(1, min(BAR_WIDTH, length))


def timeline(
    prices: list[PricePoint],
    solar: list[SolarPoint],
    tz: ZoneInfo,
    start: datetime,
    end: datetime,
    run: tuple[datetime, datetime] | None = None,
    color: bool = False,
) -> list[str]:
    """One line per local hour in [start, end): buy price bar, solar bar, '>' where the run is.

    Price bars run from the cheapest to the dearest hour shown (green = cheapest third, red =
    dearest third); solar bars are scaled to the sunniest hour shown.
    """
    hour = start.astimezone(tz).replace(minute=0, second=0, microsecond=0)
    rows = []
    while hour < end.astimezone(tz):
        nxt = hour + timedelta(hours=1)
        in_hour = [p for p in prices if hour <= p.start.astimezone(tz) < nxt]
        if in_hour:
            buy = sum(p.buy for p in in_hour) / len(in_hour)
            kwh = sum(s.kwh for s in solar if hour <= s.start.astimezone(tz) < nxt)
            marked = bool(run and run[0] < nxt.astimezone(run[0].tzinfo) and run[1] > hour)
            rows.append((hour, buy, kwh, marked))
        hour = nxt
    if not rows:
        return []

    buys = [r[1] for r in rows]
    low, high = min(buys), max(buys)
    sun_max = max(r[2] for r in rows)
    third = (high - low) / 3
    lines = ["  hour (local)  buy EUR/kWh                           solar kWh"]
    for hour, buy, kwh, marked in rows:
        pbar = _bar(buy, low, high) if high > low else "#" * BAR_WIDTH
        pcolor = GREEN if buy <= low + third else RED if buy >= high - third else ""
        sbar = "#" * max(1, round(kwh / sun_max * BAR_WIDTH)) if kwh >= 0.02 and sun_max else ""
        left = f"{buy:.3f} {pbar:<{BAR_WIDTH}}"
        mark = ">" if marked else " "
        line = (
            f"{mark} {hour:%a %H:%M}   "
            f"{_paint(left[:5], pcolor, color)}{left[5:]}"
            f"  {kwh:5.2f} {_paint(sbar, YELLOW, color)}"
        )
        lines.append(_paint(line, BOLD, color) if marked and color else line)
    return lines
