"""Render saved CSV results with Matplotlib's non-interactive backend."""

import csv
import json
from pathlib import Path

from .models import Aging

POLICY_COLORS = {"fixed": "#527b9f", "temperature": "#207758", "predictive": "#a44c23"}
HISTORY_LABELS = {
    "constant": "Constant 60 °C",
    "single_change": "One transition",
    "repeated_changes": "Repeated transitions",
}


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def save(plt, fig, directory: Path, filename: str) -> None:
    fig.tight_layout()
    fig.savefig(directory / filename, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_chemistry(plt, directory: Path, target: Path, config: dict) -> None:
    rows = read_csv(directory / "chemistry_intervals.csv")
    base_activation = config["aging"]["activation_ev"]
    activations = sorted({float(row["activation_ev"]) for row in rows})
    temperatures = range(35, 91)
    figure, axis = plt.subplots(figsize=(7, 4))
    for activation in activations:
        aging = Aging(config["aging"]["reference_c"], activation)
        axis.plot(temperatures, [aging.acceleration(value) for value in temperatures], label=f"{activation:g} eV")
    axis.set(xlabel="Temperature (°C)", ylabel="Acceleration factor", yscale="log")
    axis.legend()
    save(plt, figure, target, "temperature_acceleration.png")

    figure, (temperature_axis, damage_axis) = plt.subplots(2, 1, figsize=(8, 6), sharex=True)
    for history, label in HISTORY_LABELS.items():
        points = [
            row for row in rows if row["history"] == history and float(row["activation_ev"]) == base_activation
        ]
        edges = [float(points[0]["start_s"]) / 60, *(float(row["end_s"]) / 60 for row in points)]
        temperatures = [float(row["temperature_c"]) for row in points]
        damage = [0, *(float(row["aging_end_s"]) / 60 for row in points)]
        temperature_axis.stairs(temperatures, edges, baseline=None, label=label)
        damage_axis.plot(edges, damage, label=label)
    temperature_axis.set(ylabel="Temperature (°C)", title=f"Equal mean temperature at {base_activation:g} eV")
    damage_axis.set(xlabel="Elapsed time (min)", ylabel="Equivalent aging (min)")
    temperature_axis.legend()
    save(plt, figure, target, "equal_mean_temperature.png")


def policy_label(row: dict[str, str]) -> str:
    if row["policy"] == "fixed":
        return f'Fixed {float(row["fixed_rpm_ratio"]):.0%}'
    if row["policy"] == "predictive":
        return f'Predict {row["horizon_s"]} s'
    return "Temperature"


def plot_scenario(plt, rows: list[dict], timeseries: list[dict], target: Path, scenario: str, config: dict) -> None:
    control = config["control"]
    baseline = [
        row for row in rows if row["policy"] == "temperature"
        or (row["policy"] == "fixed" and float(row["fixed_rpm_ratio"]) == control["baseline_speed"])
        or (row["policy"] == "predictive" and int(row["horizon_s"]) == control["horizon_s"])
    ]
    figure, (load_ax, temperature_ax, damage_ax) = plt.subplots(3, 1, figsize=(9, 7), sharex=True)
    for row in baseline:
        points = [point for point in timeseries if point["run_id"] == row["run_id"]]
        times = [0, *(float(point["end_s"]) / 60 for point in points)]
        temperatures = [float(points[0]["start_c"]), *(float(point["end_c"]) for point in points)]
        damage = [0, *(float(point["aging_equivalent_s"]) / 60 for point in points)]
        color = POLICY_COLORS[row["policy"]]
        temperature_ax.plot(times, temperatures, color=color, label=policy_label(row))
        damage_ax.plot(times, damage, color=color)
    loads = [float(point["cpu_percent"]) for point in points]
    load_ax.step(times, [*loads, loads[-1]], where="post", color="#303640")
    load_ax.set(ylabel="CPU use (%)", title=scenario.replace("_", " ").title())
    temperature_ax.axhline(config["simulation"]["limit_c"], color="#555555", linestyle="--", label="Limit")
    temperature_ax.set(ylabel="Temperature (°C)")
    temperature_ax.legend()
    damage_ax.set(xlabel="Elapsed time (min)", ylabel="Equivalent aging (min)")
    save(plt, figure, target, f"{scenario}_trace.png")

    figure, (bars, tradeoff) = plt.subplots(1, 2, figsize=(12, 5))
    for index, row in enumerate(rows):
        color = POLICY_COLORS[row["policy"]]
        energy = float(row["fan_wh"])
        feasible = row["limit_ok"] == "True"
        bars.barh(index, energy, color=color, alpha=1 if feasible else 0.35)
        tradeoff.scatter(
            energy, float(row["aging_equivalent_s"]) / 60, color=color,
            marker="x" if not feasible else ("D" if row["pareto_candidate"] == "True" else "o"),
        )
    bars.set_yticks(range(len(rows)), [policy_label(row) for row in rows])
    bars.invert_yaxis()
    bars.set(xlabel="Estimated fan energy (Wh)")
    tradeoff.set(xlabel="Estimated fan energy (Wh)", ylabel="Equivalent aging (min)",
                 title="Diamond = Pareto candidate, × = above limit")
    save(plt, figure, target, f"{scenario}_energy_tradeoff.png")

    figure, axes = plt.subplots(1, 3, figsize=(11, 3.5))
    horizons = sorted(
        (row for row in rows if row["policy"] == "predictive"), key=lambda row: int(row["horizon_s"]),
    )
    seconds = [int(row["horizon_s"]) for row in horizons]
    for axis, column, divisor, label in zip(
        axes, ("peak_c", "aging_equivalent_s", "fan_wh"), (1, 60, 1),
        ("Peak temperature (°C)", "Equivalent aging (min)", "Estimated fan energy (Wh)"), strict=True,
    ):
        axis.plot(seconds, [float(row[column]) / divisor for row in horizons], marker="o", color="#a44c23")
        axis.set(xlabel="Prediction horizon (s)", ylabel=label, xticks=seconds)
    save(plt, figure, target, f"{scenario}_horizons.png")


def plot_weights(plt, rows: list[dict], target: Path, scenario: str) -> None:
    if not rows:
        return
    figure, (energy, damage) = plt.subplots(1, 2, figsize=(9, 4))
    for activation in sorted({float(row["activation_ev"]) for row in rows}):
        points = sorted(
            (row for row in rows if float(row["activation_ev"]) == activation),
            key=lambda row: float(row["weight"]),
        )
        weights = [float(row["weight"]) for row in points]
        energy.plot(weights, [float(row["fan_wh"]) for row in points], marker="o", label=f"{activation:g} eV")
        damage.plot(weights, [float(row["aging_equivalent_s"]) / 60 for row in points], marker="o")
    energy.set(xlabel="Aging weight", ylabel="Estimated fan energy (Wh)")
    energy.legend()
    damage.set(xlabel="Aging weight", ylabel="Equivalent aging (min)")
    save(plt, figure, target, f"{scenario}_weight_activation.png")


def plot_validation(plt, directory: Path, target: Path) -> None:
    rows = read_csv(directory / "temperature_validation.csv")
    figure, axis = plt.subplots(figsize=(9, 4))
    for index, segment in enumerate(dict.fromkeys(row["segment"] for row in rows)):
        points = [row for row in rows if row["segment"] == segment]
        minutes = [float(row["elapsed_s"]) / 60 for row in points]
        for column, color, label in (
            ("observed_c", "#303640", "Observed"), ("predicted_c", "#a44c23", "Predicted"),
            ("baseline_c", "#527b9f", "Constant baseline"),
        ):
            axis.plot(minutes, [float(row[column]) for row in points], color=color, label=label if index == 0 else None)
    axis.set(xlabel="Session time (min)", ylabel="Temperature indicator (°C)")
    axis.legend()
    save(plt, figure, target, "observed_temperature_validation.png")


def plot(directory: Path) -> Path:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise ValueError("plots require Matplotlib; install this project with the plots extra") from error
    validation = (directory / "temperature_validation.csv").is_file()
    chemical = (directory / "chemistry_intervals.csv").is_file()
    adaptive = (directory / "adaptive_predictions.csv").is_file()
    if not (validation or chemical or adaptive):
        raise ValueError(f"no experiment CSV files in {directory}")
    target = directory / "figures"
    target.mkdir(exist_ok=True)
    if validation:
        plot_validation(plt, directory, target)
    if adaptive:
        from .adaptive_plot import plot_adaptive
        plot_adaptive(plt, directory, target)
    if chemical:
        config = json.loads((directory / "run.json").read_text(encoding="utf-8"))["settings"]
        plot_chemistry(plt, directory, target, config)
        if (directory / "cooling_summary.csv").is_file():
            rows = read_csv(directory / "cooling_summary.csv")
            timeseries = read_csv(directory / "cooling_timeseries.csv")
            for scenario in dict.fromkeys(row["scenario"] for row in rows):
                relevant = [row for row in rows if row["scenario"] == scenario]
                plot_scenario(plt, [row for row in relevant if row["group"] == "base"], timeseries, target, scenario, config)
                plot_weights(plt, [row for row in relevant if row["group"] == "activation_weight"], target, scenario)
    return target
