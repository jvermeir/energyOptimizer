"""Appliance power profiles: one TOML file per appliance programme."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

DEFAULT_PROFILES_DIR = Path("profiles")
GRID_MINUTES = 15  # all calculations run on a 15-minute grid


class ProfileError(ValueError):
    """Raised when a profile file is missing or invalid."""


def _parse_time(value: str, key: str) -> time:
    try:
        return time.fromisoformat(value)
    except (TypeError, ValueError):
        raise ProfileError(f"{key} must be a time like '08:00', got {value!r}") from None


@dataclass(frozen=True)
class Profile:
    name: str
    interval_minutes: int
    power_w: tuple[float, ...]  # mean power per interval, starting at the start of the run
    start_granularity_minutes: int = 60
    window_start: time | None = None  # run must lie fully inside [window_start, window_end]
    window_end: time | None = None
    source: str = ""

    @property
    def duration(self) -> timedelta:
        return timedelta(minutes=self.interval_minutes * len(self.power_w))

    @property
    def energy_kwh(self) -> float:
        return sum(self.power_w) * self.interval_minutes / 60 / 1000

    @property
    def peak_w(self) -> float:
        return max(self.power_w)

    def fits_window(self, start_local: datetime) -> bool:
        """True when a run starting at `start_local` (local time) lies fully inside the window."""
        if self.window_start is None or self.window_end is None:
            return True
        end_local = start_local + self.duration
        if end_local.date() != start_local.date():
            return False
        return self.window_start <= start_local.time() and end_local.time() <= self.window_end


def parse_profile(data: dict) -> Profile:
    known = {
        "name",
        "interval_minutes",
        "power_w",
        "start_granularity_minutes",
        "window_start",
        "window_end",
        "source",
    }
    unknown = set(data) - known
    if unknown:
        raise ProfileError(f"unknown keys: {sorted(unknown)}")
    for key in ("name", "interval_minutes", "power_w"):
        if key not in data:
            raise ProfileError(f"missing key: {key}")

    power = data["power_w"]
    if not isinstance(power, list) or not power:
        raise ProfileError("power_w must be a non-empty list")
    if not all(isinstance(p, int | float) and not isinstance(p, bool) and p >= 0 for p in power):
        raise ProfileError("power_w values must be numbers >= 0")
    if sum(power) <= 0:
        raise ProfileError("power_w must contain some power")

    interval = data["interval_minutes"]
    if interval != GRID_MINUTES:
        raise ProfileError(f"interval_minutes must be {GRID_MINUTES} (the planning grid)")

    granularity = data.get("start_granularity_minutes", 60)
    if not isinstance(granularity, int) or granularity <= 0 or granularity % GRID_MINUTES:
        raise ProfileError(
            f"start_granularity_minutes must be a positive multiple of {GRID_MINUTES}"
        )

    start = _parse_time(data["window_start"], "window_start") if "window_start" in data else None
    end = _parse_time(data["window_end"], "window_end") if "window_end" in data else None
    if (start is None) != (end is None):
        raise ProfileError("window_start and window_end must be given together")
    if start and end:
        if start >= end:
            raise ProfileError("window_start must be before window_end (no midnight wrap)")
        run = timedelta(minutes=interval * len(power))
        window = datetime.combine(datetime.min, end) - datetime.combine(datetime.min, start)
        if run > window:
            raise ProfileError("the run is longer than the allowed window")

    return Profile(
        name=data["name"],
        interval_minutes=interval,
        power_w=tuple(float(p) for p in power),
        start_granularity_minutes=granularity,
        window_start=start,
        window_end=end,
        source=data.get("source", ""),
    )


def load_profile(path: Path | str) -> Profile:
    path = Path(path)
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise ProfileError(f"profile not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"invalid TOML in {path}: {exc}") from exc
    try:
        return parse_profile(data)
    except ProfileError as exc:
        raise ProfileError(f"{path}: {exc}") from exc


def load_profiles(directory: Path | str = DEFAULT_PROFILES_DIR) -> dict[str, Profile]:
    directory = Path(directory)
    if not directory.is_dir():
        raise ProfileError(f"profiles directory not found: {directory}")
    profiles: dict[str, Profile] = {}
    for path in sorted(directory.glob("*.toml")):
        profile = load_profile(path)
        if profile.name in profiles:
            raise ProfileError(f"duplicate profile name {profile.name!r} in {path}")
        profiles[profile.name] = profile
    return profiles
