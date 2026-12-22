"""Typed configuration loaded from a TOML file."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("config.toml")


class ConfigError(ValueError):
    """Raised when the configuration is missing or invalid."""


@dataclass(frozen=True)
class Location:
    latitude: float
    longitude: float


@dataclass(frozen=True)
class PvArray:
    name: str
    panels: int
    panel_wp: float
    tilt: float
    azimuth: float
    inverter_ac_w: float | None = None  # AC power limit of the array's inverter
    correction_factor: float = 1.0  # measured / modelled yield, from `energyoptimizer calibrate`

    @property
    def kwp(self) -> float:
        return self.panels * self.panel_wp / 1000


@dataclass(frozen=True)
class Tariff:
    sourcing_markup: float
    energy_tax: float
    feed_in_fee: float
    vat: float


@dataclass(frozen=True)
class Planning:
    horizon_hours: int
    start_granularity_minutes: int
    base_load_w: float = 0.0  # household load that consumes solar before an appliance can


@dataclass(frozen=True)
class Config:
    timezone: str
    location: Location
    arrays: tuple[PvArray, ...]
    system_loss: float
    solar_models: tuple[str, ...]  # weather models for the uncertainty band; empty = best_match
    tariff: Tariff
    planning: Planning

    @property
    def total_kwp(self) -> float:
        return sum(a.kwp for a in self.arrays)


def _section(data: dict, key: str) -> dict:
    try:
        value = data[key]
    except KeyError:
        raise ConfigError(f"missing section [{key}]") from None
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table")
    return value


def _build(cls, table: dict, where: str):
    try:
        return cls(**table)
    except TypeError as exc:
        raise ConfigError(f"invalid [{where}]: {exc}") from exc


def parse_config(data: dict) -> Config:
    arrays_raw = data.get("arrays")
    if not arrays_raw:
        raise ConfigError("at least one [[arrays]] entry is required")
    arrays = tuple(_build(PvArray, a, "arrays") for a in arrays_raw)
    for a in arrays:
        if not 0 <= a.tilt <= 90:
            raise ConfigError(f"array {a.name}: tilt must be 0-90 degrees")
        if not 0 <= a.azimuth < 360:
            raise ConfigError(f"array {a.name}: azimuth must be 0-359 degrees")
        if not 0.2 <= a.correction_factor <= 3:
            raise ConfigError(f"array {a.name}: correction_factor must be between 0.2 and 3")
        if a.inverter_ac_w is not None and a.inverter_ac_w <= 0:
            raise ConfigError(f"array {a.name}: inverter_ac_w must be positive")
        if a.panels <= 0 or a.panel_wp <= 0:
            raise ConfigError(f"array {a.name}: panels and panel_wp must be positive")

    solar = _section(data, "solar")
    system_loss = solar.get("system_loss")
    if system_loss is None or not 0 <= system_loss < 1:
        raise ConfigError("[solar] system_loss must be a fraction between 0 and 1")

    models = solar.get("models", [])
    if not isinstance(models, list) or not all(isinstance(m, str) and m for m in models):
        raise ConfigError("[solar] models must be a list of weather model names")

    planning = _build(Planning, _section(data, "planning"), "planning")
    if planning.start_granularity_minutes <= 0 or planning.horizon_hours <= 0:
        raise ConfigError("[planning] values must be positive")
    if planning.base_load_w < 0:
        raise ConfigError("[planning] base_load_w cannot be negative")

    try:
        timezone = data["timezone"]
    except KeyError:
        raise ConfigError("missing key: timezone") from None

    return Config(
        timezone=timezone,
        location=_build(Location, _section(data, "location"), "location"),
        arrays=arrays,
        system_loss=system_loss,
        solar_models=tuple(models),
        tariff=_build(Tariff, _section(data, "tariff"), "tariff"),
        planning=planning,
    )


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> Config:
    path = Path(path)
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise ConfigError(
            f"config file not found: {path} (copy config.example.toml to config.toml and edit it)"
        ) from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    return parse_config(data)
