# Energy optimizer: design and roadmap

The energy optimizer advises the cheapest moment to run flexible appliances (dishwasher, washing machine)
for a Dutch household with a dynamic energy contract (Frank Energie) and solar panels. It combines

- the electricity price per hour / 15 minutes (day-ahead market plus supplier markup, energy tax and VAT),
- the expected yield of the solar panels (weather forecast and a PV model),
- the power profile of the appliance,

and prints the start time (or the "start delay" to set on the appliance) with the lowest cost.

Scope: advice only, started by hand from a terminal. No appliance control, no battery, no cloud service.

## 1. Cost model

For a candidate start, each 15-minute slot of the run costs

    solar_used * sell_price + (energy - solar_used) * buy_price
    solar_used = min(appliance energy, forecast solar surplus)

Solar used by the appliance is valued at the feed-in price it no longer earns. The solar surplus is the
forecast production minus a constant household base load (config `base_load_w`).

- `buy_price` = (market price + supplier markup + energy tax) x (1 + VAT), per slot, from the supplier API.
- `sell_price` = (market price - `feed_in_fee`) x (1 + VAT). Frank Energie currently pays market price plus
  a small bonus, so the fee is configured as a negative number.
- Since 2027-01-01 net metering (salderingsregeling) no longer applies, so buy and sell price are two
  separate series. Energy tax is only paid on bought energy, which is what makes self-consumption valuable.
- Fixed monthly costs (delivery fee, grid fee, tax credit) do not depend on timing and are ignored.

Optimizer: brute force over candidate starts on a 15-minute grid (start step = the appliance's start-delay
granularity, normally whole hours), within a horizon (default 24 h), an optional allowed window (washing
machine: daytime only) and an optional `--ready-by` deadline. A candidate is only feasible when prices are
known for the whole run.

## 2. Data sources

| need | source | notes |
|---|---|---|
| Hourly prices incl. components | Frank Energie GraphQL API (`marketPrices(date:)`) | Unofficial API, needs no key. Today and, from about 13:00, tomorrow. Gives `marketPrice`, VAT, `sourcingMarkupPrice`, `energyTaxPrice`. |
| Wholesale fallback | Energy-Charts API (Fraunhofer ISE, source Bundesnetzagentur / SMARD.de, CC BY 4.0) | No key, 15-minute day-ahead price. Markup, tax and VAT come from the config. |
| Irradiance and temperature forecast | Open-Meteo (free for non-commercial use, no key) | `global_tilted_irradiance` for a given tilt and azimuth, 15-minute data, several weather models in one request. |
| Historical weather | Open-Meteo archive | Hourly reanalysis, used for calibration and backtests. |
| Household usage (optional) | Frank Energie monthly CSV download | Import, export and market price per slot. Used for base load, tilt fit and backtest. Never committed. |
| Appliance profiles | manufacturer data / energy label, better: measured with a smart plug | `profiles/*.toml` |
| Actual yield (optional) | readings of the inverter display (E-total) | `reading add`, `calibrate` |

## 3. Components

    prices/      Frank client, Energy-Charts fallback, day cache, provider combining them
    solar/       Open-Meteo client, PV model, per-array forecast, weather-model ensemble, calibration
    appliances/  validated TOML power profiles (15-minute grid, start step, optional window)
    optimizer    candidate evaluation, scenario comparison (low / median / high sun)
    usage        Frank CSV loader, monthly summary, base load estimate
    backtest     replay of the optimizer on past days
    history      SQLite store of inverter readings
    render       terminal timeline of prices and solar
    cli          energyoptimizer plan | prices | solar | appliances | usage | backtest | reading | calibrate

Python >= 3.11, run with `uv`. Runtime dependency: `httpx` only. The PV model is a small own implementation
(irradiance on the tilted plane from Open-Meteo, temperature derating -0.45 %/K with NOCT 45, a flat system
loss factor, optional per-array inverter AC limit and a calibration factor).

## 4. Solar forecast and uncertainty

Weather models disagree strongly on cloudy days (a factor of about 2 in irradiance for the next day is
normal). `[solar] models` lists several Open-Meteo models. Per 15-minute slot the optimizer uses the median
over the models; low and high are the lowest and highest model. `plan` shows the cost range of each option,
the best start under low and high sun, the extra cost of the recommended start in each scenario and the start
with the smallest worst-case regret.

Calibration without a meter: `reading add <array> <E-total kWh>` stores a reading of the inverter display
(ideally after sunset); `calibrate` compares each period between two readings with the archive model per
array and suggests a `correction_factor`. Periods with gaps in the weather data, a falling E-total or too
little modelled yield are ignored, and a warning is printed below 14 days of data.

Fitting installation parameters on usage data: with a year of Frank CSV files the monthly ratio between
exported energy (plus base load) and modelled production reveals a wrong tilt (a seasonal pattern in the
ratio). The tilt in the example config was fitted this way.

Inverter AC limits are optional config. If the stated inverter ratings contradict observed export peaks they
should not be used as clipping limits.

## 5. Backtest

`energyoptimizer backtest <appliance> [--plan-at HH:MM]` replays the optimizer on the days of the usage files:
real prices, 2026 markup and tax, solar from the weather archive (a perfect forecast, so the solar part is an
upper bound). Each day the appliance is planned at a fixed time with the information available then (prices
for tomorrow only after 13:00). It reports the cost per cycle for "start at once", a random feasible start and
the optimized start, plus the split between price shifting and solar.

Result for one household over one year (one cycle a day, dishwasher eco programme planned at 20:00):
about EUR 0.30 per cycle when started at once, EUR 0.22 at a random time and EUR 0.10 optimized. Roughly 90 %
of the saving comes from shifting to cheap hours, only about 10 % from solar, because feed-in is paid at nearly
the market price. The saving is largest in spring and summer and small in winter. A washing machine saves about
half as much per cycle. Real households run fewer than one cycle a day, so yearly savings are correspondingly
lower (tens of euros per year).

## 6. Assumptions and limitations

- The appliance profiles in `profiles/` are placeholders derived from datasheets of sibling models. Measure
  your own appliance for accurate results; the shape matters only for how heating phases line up with prices.
- The household base load is a constant. Real load varies, and only a surplus above it is assumed available.
- Solar forecast errors are covered only by the model spread, not by a calibrated error distribution.
- Prices beyond what is published are not forecast. A price forecast model is not built.
- The 2027 energy tax rate is not in the API yet; update `energy_tax` in the config when it is.
- The Frank Energie API is unofficial and may change. Tariff rules (feed-in bonus, tax) may change.
- Appliances are optimized one at a time; overlapping runs and the fuse limit are not considered.

## 7. Status

| milestone | state |
|---|---|
| M0 project skeleton (config, CLI, tests, ruff) | done |
| M1 price client (Frank, Energy-Charts fallback, cache) | done |
| M2 solar forecast (Open-Meteo, PV model) | done |
| M3 appliance profiles | done (placeholder profiles) |
| M4 optimizer and `plan` command | done |
| M5 calibration and reading history | done |
| M6 output extras (timeline, start-delay hint, `plan all`) | done |
| uncertainty band over several weather models | done |
| usage loader, tilt fit, base load, backtest | done |
| price forecast beyond published prices | not built |
| several appliances at once (fuse limit, overlap) | not built |
| notifications, smart plug measurement, P1 reader | not built |
