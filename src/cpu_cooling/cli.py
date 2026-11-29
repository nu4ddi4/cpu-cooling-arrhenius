"""Command-line access to the four experiment stages."""

import argparse
from pathlib import Path

from .adaptive import run_adaptive
from .calibrate import calibrate
from .collect import collect
from .forecast import forecast
from .plot import plot
from .simulate import simulate


def main() -> int:
    parser = argparse.ArgumentParser(description="Arrhenius aging and virtual CPU cooling")
    commands = parser.add_subparsers(dest="command", required=True)

    collect_parser = commands.add_parser("collect", help="record read-only Linux telemetry")
    collect_parser.add_argument("--out", type=Path, required=True)
    collect_parser.add_argument("--interval-s", type=float, default=1)
    collect_parser.add_argument("--duration-s", type=float, default=900)
    collect_parser.add_argument("--ambient-c", type=float)

    calibrate_parser = commands.add_parser("calibrate", help="fit and score an observed temperature model")
    calibrate_parser.add_argument("--train", type=Path, nargs=2, required=True)
    calibrate_parser.add_argument("--holdout", type=Path, required=True)
    calibrate_parser.add_argument("--expected-interval-s", type=float, default=1)
    calibrate_parser.add_argument("--out", type=Path, required=True)

    adaptive_parser = commands.add_parser("calibrate-adaptive", help="compare chronological model updates")
    adaptive_parser.add_argument("--train", type=Path, nargs=2, required=True)
    adaptive_parser.add_argument("--evaluate", type=Path, nargs="+", required=True)
    adaptive_parser.add_argument("--config", type=Path, default=Path("configs/adaptive.toml"))
    adaptive_parser.add_argument("--out", type=Path, required=True)
    adaptive_parser.add_argument("--last-work-range-s", nargs=2, type=float, metavar=("START", "END"))

    forecast_parser = commands.add_parser("forecast", help="forecast from a read-only live CPU sample")
    forecast_parser.add_argument("--from", dest="directory", type=Path, required=True)
    forecast_parser.add_argument("--seconds", type=int, default=60)
    forecast_parser.add_argument("--out", type=Path, required=True)

    sim_parser = commands.add_parser("simulate", help="run temperature-history and virtual cooling experiments")
    sim_parser.add_argument("--config", type=Path, default=Path("configs/default.toml"))
    sim_parser.add_argument("--out", type=Path, required=True)
    sim_parser.add_argument("--chemistry-only", action="store_true")
    sim_parser.add_argument("--integration-s", type=float)
    sim_parser.add_argument("--replay", type=Path)
    sim_parser.add_argument("--replay-source", choices=("observed_local", "observed_server"))
    sim_parser.add_argument("--replay-interval-s", type=float, default=1)

    plot_parser = commands.add_parser("plot", help="render charts from an existing result directory")
    plot_parser.add_argument("--from", dest="directory", type=Path, required=True)

    args = parser.parse_args()
    try:
        if args.command == "collect":
            rows = collect(args.out, args.interval_s, args.duration_s, args.ambient_c)
            print(f"{args.out} ({rows} rows)")
        elif args.command == "calibrate":
            calibrate(args.train, args.holdout, args.expected_interval_s, args.out)
            print(args.out)
        elif args.command == "calibrate-adaptive":
            phase = None if args.last_work_range_s is None else tuple(args.last_work_range_s)
            run_adaptive(args.config, args.train, args.evaluate, args.out, phase)
            print(args.out)
        elif args.command == "forecast":
            forecast(args.directory, args.seconds, args.out)
            print(args.out)
        elif args.command == "simulate":
            if bool(args.replay) != bool(args.replay_source):
                parser.error("--replay and --replay-source must be specified together")
            if args.replay and args.chemistry_only:
                parser.error("--replay applies to virtual cooling, not --chemistry-only")
            simulate(
                args.config, args.out, args.chemistry_only, args.integration_s,
                args.replay, args.replay_source, args.replay_interval_s,
            )
            print(args.out)
        elif args.command == "plot":
            print(plot(args.directory))
    except KeyboardInterrupt:
        parser.exit(130, "Stopped. A partial collection or result may remain.\n")
    except (OSError, ValueError, OverflowError) as error:
        parser.exit(1, f"{error}\n")
    return 0
