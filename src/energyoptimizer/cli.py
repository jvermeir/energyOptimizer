"""Command line interface."""

from __future__ import annotations

import argparse
import calendar
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__
from .appliances import DEFAULT_PROFILES_DIR, Profile, ProfileError, load_profiles
from .backtest import CycleResult, run_backtest
from .config import DEFAULT_CONFIG_PATH, Config, ConfigError, load_config
from .history import DEFAULT_DB_PATH, HistoryError, HistoryStore, Reading
from .optimizer import Candidate, compare_scenarios, floor_to_slot, next_occurrence, plan
from .prices import PriceProvider, PriceSourceError
from .render import timeline as render_timeline
from .render import use_color
from .solar import SolarForecaster, SolarSourceError
from .solar.calibration import calibrate_array
from .usage import DEFAULT_DATA_DIR, UsageError, load_usage, monthly_summary, to_price_points


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="energyoptimizer", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG_PATH, help="path to config.toml"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("config", help="show the loaded configuration summary")
    prices = sub.add_parser("prices", help="show buy/sell prices per interval")
    prices.add_argument("--days", type=int, default=2, help="number of days from today (default 2)")
    prices.add_argument(
        "--month", metavar="YYYY-MM", help="show only the monthly average (compare with an invoice)"
    )
    solar = sub.add_parser("solar", help="show expected solar production")
    solar.add_argument("--days", type=int, default=2, help="number of days from today (default 2)")
    solar.add_argument(
        "--month", metavar="YYYY-MM", help="modelled production of a past month (hourly archive)"
    )
    sub.add_parser("appliances", help="list the appliance profiles")
    reading = sub.add_parser("reading", help="inverter E-total readings for calibration")
    reading_sub = reading.add_subparsers(dest="reading_command", required=True)
    add = reading_sub.add_parser("add", help="record an inverter E-total reading (kWh)")
    add.add_argument("array", help="array name from config.toml (one inverter per array)")
    add.add_argument("e_total", type=float, help="E-total shown on the inverter display, kWh")
    add.add_argument("--at", metavar="ISO", help="time of the reading, local (default: now)")
    reading_sub.add_parser("list", help="list recorded readings")
    usage = sub.add_parser(
        "usage", help="summarize the Frank usage CSV files (import, export, base load)"
    )
    usage.add_argument(
        "--data", type=Path, default=DEFAULT_DATA_DIR, help="directory with CSV files"
    )
    bt = sub.add_parser("backtest", help="replay the optimizer on the usage files (real prices)")
    bt.add_argument("appliance", help="profile name")
    bt.add_argument("--plan-at", metavar="HH:MM", default="20:00", help="time of day of planning")
    bt.add_argument("--data", type=Path, default=DEFAULT_DATA_DIR, help="directory with CSV files")
    sub.add_parser("calibrate", help="compare readings with the model, suggest correction factors")
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="history database (default .data/history.db)",
    )
    planner = sub.add_parser("plan", help="advise the cheapest start time for an appliance")
    planner.add_argument("appliance", help="profile name (see appliances), or 'all'")
    planner.add_argument(
        "--timeline", action="store_true", help="show hourly price and solar chart"
    )
    planner.add_argument("--ready-by", metavar="HH:MM", help="the run must be finished by then")
    planner.add_argument("--top", type=int, default=5, help="number of alternatives to show")
    planner.add_argument("--now", metavar="ISO", help="planning moment (default: current time)")
    parser.add_argument(
        "--profiles", type=Path, default=DEFAULT_PROFILES_DIR, help="directory with profile files"
    )
    return parser


def show_prices(config: Config, provider: PriceProvider, days: int, month: str | None) -> None:
    tz = ZoneInfo(config.timezone)
    if month:
        year, mon = (int(x) for x in month.split("-"))
        start = date(year, mon, 1)
        end = date(year, mon, calendar.monthrange(year, mon)[1])
    else:
        start = datetime.now(tz).date()
        end = start + timedelta(days=days - 1)
    points = provider.get_prices(start, end)
    if not points:
        print("no prices available for this period")
        return
    if month:
        n = len(points)
        print(f"{n} intervals, source(s): {', '.join(sorted({p.source for p in points}))}")
        print(f"average market price (excl. VAT): {sum(p.market for p in points) / n:.4f} EUR/kWh")
        print(f"average buy price (incl. VAT, tax):  {sum(p.buy for p in points) / n:.4f} EUR/kWh")
        return
    cheapest = min(p.buy for p in points)
    print("start (local)      market    buy   sell  source")
    for p in points:
        local = p.start.astimezone(tz).strftime("%a %d-%m %H:%M")
        mark = "  <- cheapest" if p.buy == cheapest else ""
        sell = p.sell(config.tariff)
        print(f"{local}  {p.market:7.4f} {p.buy:6.4f} {sell:6.4f}  {p.source}{mark}")


def show_solar(config: Config, forecaster: SolarForecaster, days: int, month: str | None) -> None:
    tz = ZoneInfo(config.timezone)
    if month:
        year, mon = (int(x) for x in month.split("-"))
        start = date(year, mon, 1)
        end = date(year, mon, calendar.monthrange(year, mon)[1])
        points = forecaster.historical(start, end)
        total = sum(p.kwh for p in points)
        print(
            f"modelled production {month}: {total:.0f} kWh ({config.total_kwp:.3f} kWp installed)"
        )
        return
    scenarios = forecaster.forecast_scenarios(days)
    first = datetime.now(tz).date()
    hourly: dict[datetime, float] = {}
    for p in scenarios["median"]:
        local = p.start.astimezone(tz)
        if local.date() < first:
            continue
        key = local.replace(minute=0, second=0, microsecond=0)
        hourly[key] = hourly.get(key, 0.0) + p.kwh
    print("hour (local)    kWh (median of weather models)")
    for hour, kwh in hourly.items():
        if kwh >= 0.005:
            print(f"{hour.strftime('%a %d-%m %H:%M')}  {kwh:6.3f}  {'#' * round(kwh * 20)}")

    def day_totals(points) -> dict[date, float]:
        totals: dict[date, float] = {}
        for p in points:
            day = p.start.astimezone(tz).date()
            if day >= first:
                totals[day] = totals.get(day, 0.0) + p.kwh
        return totals

    median, low, high = (day_totals(scenarios[n]) for n in ("median", "low", "high"))
    has_band = scenarios["low"] is not scenarios["median"]
    for day, kwh in median.items():
        if kwh >= 0.005:
            band = f" (models {low[day]:.2f} .. {high[day]:.2f})" if has_band else ""
            print(f"total {day.strftime('%a %d-%m')}: {kwh:.2f} kWh{band}")


TAX_SENSITIVITY = (0.05, 0.09, 0.12)  # marginal energy tax per kWh excl. VAT, EUR


def fmt_delay(delay: timedelta) -> str:
    hours, minutes = divmod(int(delay.total_seconds() // 60), 60)
    if not hours and not minutes:
        return "now"
    return f"{hours} h" + (f" {minutes:02d} min" if minutes else "")


def print_scenario_summary(
    comparison, best: Candidate, tz: ZoneInfo, models: tuple[str, ...]
) -> None:
    print(f"\nSun uncertainty ({len(models)} weather models, low = lowest model, high = highest):")
    for name in ("low", "median", "high"):
        ranked = comparison.ranked.get(name)
        if not ranked:
            continue
        top = ranked[0]
        extra = comparison.costs[name].get(best.start, top.cost_eur) - top.cost_eur
        print(
            f"  {name + ' sun:':<12} best start in {fmt_delay(top.delay)} "
            f"({top.start.astimezone(tz):%a %d-%m %H:%M}), cost EUR {top.cost_eur:.3f}; "
            f"the recommended start costs EUR {extra:.3f} more"
        )
    robust = comparison.robust_start
    if robust and robust != best.start:
        delay = robust - best.start + best.delay
        print(
            f"  Most robust start (smallest worst-case regret): in {fmt_delay(delay)} "
            f"({robust.astimezone(tz):%a %d-%m %H:%M}), at most "
            f"EUR {comparison.regret[robust]:.3f} above the best in any scenario"
        )
    elif robust:
        print(
            f"  The recommended start is also the most robust one "
            f"(worst case EUR {comparison.regret[robust]:.3f} above the best of a scenario)"
        )


def show_plan(
    config: Config,
    profile: Profile,
    provider: PriceProvider,
    forecaster: SolarForecaster,
    now: datetime,
    ready_by: time | None,
    top: int,
    show_timeline: bool = False,
) -> int:
    tz = ZoneInfo(config.timezone)
    horizon = config.planning.horizon_hours
    local_now = now.astimezone(tz)
    deadline = next_occurrence(local_now, ready_by) if ready_by else None
    last = local_now + timedelta(hours=horizon) + profile.duration
    if deadline:
        last = min(last, deadline)
    prices = provider.get_prices(local_now.date(), last.date())
    scenarios = forecaster.forecast_scenarios(days=(last.date() - local_now.date()).days + 2)
    solar = scenarios["median"]
    has_band = scenarios["low"] is not solar
    base_load = config.planning.base_load_w
    comparison = compare_scenarios(
        profile, prices, scenarios, config.tariff, now, horizon, tz, deadline, base_load
    )
    ranked = comparison.ranked["median"]

    def run(extra_tax: float = 0.0) -> list[Candidate]:
        return plan(
            profile, prices, solar, config.tariff, now, horizon, tz, deadline, extra_tax, base_load
        )

    hours, minutes = divmod(int(profile.duration.total_seconds() // 60), 60)
    base = floor_to_slot(now).astimezone(tz)
    print(f"{profile.name}: {hours} h {minutes:02d} min, {profile.energy_kwh:.2f} kWh")
    print(f"planning from {base:%a %d-%m %H:%M} (start now = delay 0)")
    if profile.window_start and profile.window_end:
        print(f"allowed window {profile.window_start:%H:%M}-{profile.window_end:%H:%M}")
    if deadline:
        print(f"ready by {deadline:%a %d-%m %H:%M}")
    if not ranked:
        print("no feasible start: prices not available for the whole run in the allowed period")
        return 1

    best = ranked[0]
    start_now = next((c for c in ranked if not c.delay), None)
    local_start = best.start.astimezone(tz)
    print(
        f"\nBest: start in {fmt_delay(best.delay)} ({local_start:%a %d-%m %H:%M}), "
        f"cost EUR {best.cost_eur:.3f}"
    )
    if start_now and best is not start_now:
        saving = start_now.cost_eur - best.cost_eur
        print(
            f"saves EUR {saving:.3f} ({saving / start_now.cost_eur:.0%}) vs start now "
            f"(EUR {start_now.cost_eur:.3f})"
        )
    elif start_now:
        print("starting now is already the cheapest option")
    if best.delay:
        print(
            f"-> At {base:%H:%M} set the start delay to {fmt_delay(best.delay)} "
            f"(re-run the plan if starting later)"
        )
    else:
        print("-> Start now")

    shown = ranked[:top]
    if start_now and start_now not in shown:
        shown.append(start_now)
    band_head = "  cost range (sun low..high)" if has_band else ""
    print(f"\n  delay    start (local)      cost EUR  solar  avg buy EUR/kWh{band_head}")
    for c in shown:
        label = "  <- start now" if c is start_now else ""
        band = ""
        if has_band:
            low, high = comparison.cost_range(c.start)
            band = f"   {low:.3f} .. {high:.3f}"
        print(
            f"  {fmt_delay(c.delay):<8} {c.start.astimezone(tz):%a %d-%m %H:%M}  "
            f"{c.cost_eur:8.3f}  {c.solar_share:5.0%}  {c.avg_buy_price:8.4f}{band}{label}"
        )
    if has_band:
        print_scenario_summary(comparison, best, tz, config.solar_models)

    if show_timeline:
        run_span = (best.start, best.start + profile.duration)
        end = max(c.start for c in ranked) + profile.duration
        lines = render_timeline(prices, solar, tz, now, end, run_span, use_color(sys.stdout))
        print("\n" + "\n".join(lines) + "\n  (> = the recommended run)")

    print("\nBest start for marginal energy tax per kWh excl. VAT (2027 rate unverified):")
    for tax in TAX_SENSITIVITY:
        alt = run(tax - config.tariff.energy_tax)[0]
        print(f"  {tax:.2f}: in {fmt_delay(alt.delay)} ({alt.start.astimezone(tz):%a %d-%m %H:%M})")
    print(
        f"\nNote: a household base load of {base_load:g} W is subtracted from the solar forecast."
    )
    return 0


def show_backtest(
    config: Config, profile: Profile, slots, forecaster: SolarForecaster, plan_at: time
) -> int:
    tz = ZoneInfo(config.timezone)
    prices = to_price_points(slots, config.tariff)
    first = slots[0].start.astimezone(tz).date() + timedelta(days=1)
    last = slots[-1].end.astimezone(tz).date() - timedelta(days=2)
    solar = forecaster.historical(first - timedelta(days=1), last + timedelta(days=4))
    result = run_backtest(
        profile,
        prices,
        solar,
        config.tariff,
        tz,
        config.planning.horizon_hours,
        plan_at,
        first,
        last,
        config.planning.base_load_w,
    )
    cycles = result.cycles
    if not cycles:
        print("no days could be replayed (missing price or solar data)")
        return 1
    n = len(cycles)
    base, best = sum(c.baseline_cost for c in cycles), sum(c.best_cost for c in cycles)
    price_only = sum(c.price_only_cost for c in cycles)
    average = sum(c.average_cost for c in cycles)
    span = f"{cycles[0].day} .. {cycles[-1].day}"
    print(
        f"{profile.name}: planned daily at {plan_at:%H:%M}, {n} days replayed ({span}), "
        f"{result.skipped} skipped"
    )
    print(
        f"start at once at the planning time: EUR {base / n:.3f} per cycle, EUR {base:.2f} in total"
    )
    for label, total in (("random feasible start", average), ("optimized", best)):
        print(f"{label + ':':<36}EUR {total / n:.3f} per cycle, EUR {total:.2f} in total")
    for label, ref in (("start at once", base), ("random start", average)):
        saving = ref - best
        print(
            f"saving vs {label + ':':<14} EUR {saving / n:.3f} per cycle ({saving / ref:.0%}), "
            f"about EUR {saving / n * 365:.0f} per year at one cycle a day"
        )
    print(
        f"  split vs start at once: price shifting EUR {base - price_only:.2f}, "
        f"solar adds EUR {price_only - best:.2f}"
    )
    print("\nmonth    cycles  saving EUR  per cycle  mean start delay")
    months: dict[str, list[CycleResult]] = {}
    for c in cycles:
        months.setdefault(c.day.strftime("%Y-%m"), []).append(c)
    for month, group in months.items():
        saving = sum(c.saving for c in group)
        delay = sum(c.best_delay.total_seconds() for c in group) / len(group) / 3600
        print(
            f"{month}  {len(group):6d}  {saving:10.2f}  {saving / len(group):9.3f}  {delay:8.1f} h"
        )
    print(
        "\nNote: solar comes from the weather archive (a perfect forecast); prices are the real "
        "ones from the usage files."
    )
    return 0


def show_calibration(config: Config, store: HistoryStore, forecaster: SolarForecaster) -> int:
    tz = ZoneInfo(config.timezone)
    readings = store.list()
    if len({r.array for r in readings if sum(1 for x in readings if x.array == r.array) >= 2}) == 0:
        print("need at least two readings per array; add them with: energyoptimizer reading add")
        return 1
    start = min(r.taken_at for r in readings).astimezone(tz).date() - timedelta(days=1)
    end = max(r.taken_at for r in readings).astimezone(tz).date() + timedelta(days=1)
    modelled = forecaster.historical_by_array(start, end)
    for array in config.arrays:
        cal = calibrate_array(array.name, readings, modelled[array.name])
        print(
            f"\n{array.name} ({array.kwp:.3f} kWp), "
            f"current correction_factor {array.correction_factor}"
        )
        if not cal.periods:
            print("  fewer than two readings")
            continue
        print("  period (local)                 days  measured  modelled  ratio")
        for p in cal.periods:
            ratio = f"{p.ratio:5.2f}" if p.ratio is not None else "    -"
            span = f"{p.start.astimezone(tz):%d-%m %H:%M} .. {p.end.astimezone(tz):%d-%m %H:%M}"
            note = f"  ignored: {p.problem}" if p.problem else ""
            print(
                f"  {span:<30} {p.days:5.1f} {p.measured_kwh:8.1f}  {p.modelled_kwh:8.1f}  "
                f"{ratio}{note}"
            )
        factor = cal.factor
        if factor is None:
            print("  no usable period yet")
            continue
        print(
            f"  suggested correction_factor = {factor:.3f} from {len(cal.used)} period(s), "
            f"{cal.days:.0f} days; mean error of the model {cal.mean_abs_error:.0%} per period"
        )
        if not cal.reliable:
            print(
                "  note: under 14 days of data, weather noise dominates; treat as indication only"
            )
    print("\nPut the factors in config.toml as correction_factor under each [[arrays]] entry.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.command == "config":
        print(
            f"location: {config.location.latitude}, {config.location.longitude} ({config.timezone})"
        )
        for a in config.arrays:
            print(
                f"array {a.name}: {a.panels} x {a.panel_wp:g} Wp = {a.kwp:.3f} kWp, "
                f"tilt {a.tilt:g}, azimuth {a.azimuth:g}"
            )
        print(f"total: {config.total_kwp:.3f} kWp")

    if args.command == "prices":
        try:
            show_prices(config, PriceProvider(config), args.days, args.month)
        except PriceSourceError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "appliances":
        try:
            profiles = load_profiles(args.profiles)
        except ProfileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        for p in profiles.values():
            window = (
                f", window {p.window_start:%H:%M}-{p.window_end:%H:%M}" if p.window_start else ""
            )
            hours, minutes = divmod(int(p.duration.total_seconds() // 60), 60)
            print(
                f"{p.name}: {hours} h {minutes:02d} min, {p.energy_kwh:.2f} kWh, "
                f"peak {p.peak_w:g} W, start step {p.start_granularity_minutes} min{window}"
            )

    if args.command == "plan":
        try:
            profiles = load_profiles(args.profiles)
            if args.appliance != "all" and args.appliance not in profiles:
                names = ", ".join(profiles)
                print(
                    f"error: unknown appliance {args.appliance!r} (available: {names}, all)",
                    file=sys.stderr,
                )
                return 2
            tz = ZoneInfo(config.timezone)
            now = (
                datetime.fromisoformat(args.now).replace(tzinfo=tz)
                if args.now
                else datetime.now(tz)
            )
            ready_by = time.fromisoformat(args.ready_by) if args.ready_by else None
            provider, forecaster = PriceProvider(config), SolarForecaster(config)
            chosen = (
                list(profiles.values()) if args.appliance == "all" else [profiles[args.appliance]]
            )
            code = 0
            for i, profile in enumerate(chosen):
                if i:
                    print("\n" + "=" * 60 + "\n")
                code = max(
                    code,
                    show_plan(
                        config,
                        profile,
                        provider,
                        forecaster,
                        now,
                        ready_by,
                        args.top,
                        args.timeline,
                    ),
                )
            return code
        except (ProfileError, PriceSourceError, SolarSourceError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "reading":
        store = HistoryStore(args.db)
        try:
            if args.reading_command == "add":
                if args.array not in {a.name for a in config.arrays}:
                    names = ", ".join(a.name for a in config.arrays)
                    print(
                        f"error: unknown array {args.array!r} (available: {names})", file=sys.stderr
                    )
                    return 2
                tz = ZoneInfo(config.timezone)
                at = (
                    datetime.fromisoformat(args.at).replace(tzinfo=tz)
                    if args.at
                    else datetime.now(tz)
                )
                store.add(Reading(args.array, at, args.e_total))
                print(f"recorded {args.array}: {args.e_total:g} kWh at {at:%Y-%m-%d %H:%M}")
            else:
                for r in store.list():
                    print(f"{r.array:<22} {r.taken_at:%Y-%m-%d %H:%M}  {r.e_total_kwh:10.1f} kWh")
        except (HistoryError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "usage":
        try:
            slots = load_usage(args.data, config.timezone)
        except UsageError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print("month     import kWh  export kWh  peak export kW  base load W (dark-hour median)")
        for m in monthly_summary(slots, ZoneInfo(config.timezone)):
            print(
                f"{m.month}  {m.import_kwh:10.1f}  {m.export_kwh:10.1f}  {m.peak_export_kw:14.2f}"
                f"  {m.base_load_w:10.0f}"
            )
        total_i = sum(s.import_kwh for s in slots)
        total_e = sum(s.export_kwh for s in slots)
        print(f"total     {total_i:10.1f}  {total_e:10.1f}")
        return 0

    if args.command == "backtest":
        try:
            profiles = load_profiles(args.profiles)
            if args.appliance not in profiles:
                print(f"error: unknown appliance {args.appliance!r}", file=sys.stderr)
                return 2
            slots = load_usage(args.data, config.timezone)
            return show_backtest(
                config,
                profiles[args.appliance],
                slots,
                SolarForecaster(config),
                time.fromisoformat(args.plan_at),
            )
        except (UsageError, ProfileError, SolarSourceError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "calibrate":
        try:
            return show_calibration(config, HistoryStore(args.db), SolarForecaster(config))
        except (SolarSourceError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "solar":
        try:
            show_solar(config, SolarForecaster(config), args.days, args.month)
        except SolarSourceError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
