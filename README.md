# energyoptimizer

Advises the cheapest start time for a dishwasher and washing machine in a Dutch household with a dynamic
energy contract (Frank Energie) and solar panels. It combines hourly prices, a solar yield forecast and the
power profile of the appliance, and prints the start delay to set. Advice only: it does not control anything.
See [plan.md](plan.md) for the design.

Not affiliated with Frank Energie, Open-Meteo or Energy-Charts. The Frank Energie API is unofficial and may
change without notice. Prices and savings are indicative; use at your own risk.

## Setup

    uv sync
    cp config.example.toml config.toml     # then edit: location, panels, tariff, base load
    uv run pytest                          # the tests need no network, no personal data

`config.toml` is git-ignored. The example describes 18 panels in two south facing arrays at 50 degrees tilt
(2.55 kWp + 1.84 kWp); replace it with your own installation. Appliance profiles in `profiles/` are
placeholders: measure your own appliance (a smart plug with energy metering is enough) and edit the files.

## Usage

    uv run energyoptimizer plan dishwasher_eco            # cheapest start, with the start delay to set
    uv run energyoptimizer plan all --timeline            # all appliances, with an hourly price/solar chart
    uv run energyoptimizer plan dishwasher_eco --ready-by 07:00
    uv run energyoptimizer prices | solar | appliances    # inspect the inputs
    uv run energyoptimizer usage                          # summarize your Frank CSV downloads in data/
    uv run energyoptimizer backtest dishwasher_eco        # replay a year of real prices (also: --plan-at 08:00)
    uv run energyoptimizer reading add <array> <E-total>  # inverter reading for calibration
    uv run energyoptimizer calibrate                      # suggests correction_factor per array

`data/` (your own Frank usage CSV files), `.data/` (readings) and `.cache/` are git-ignored: they contain
personal consumption data and must never be committed.

## Development

    uv run ruff check . && uv run ruff format --check .
    uv run pytest

## Data sources and attribution

- Prices: Frank Energie GraphQL API; fallback [Energy-Charts](https://energy-charts.info) (Fraunhofer ISE,
  data from Bundesnetzagentur | SMARD.de, CC BY 4.0).
- Weather: [Open-Meteo](https://open-meteo.com) (CC BY 4.0, free for non-commercial use).
