"""Figures for recorded-temperature calibration and forecasting."""

from collections import defaultdict
from pathlib import Path

from .adaptive import LOAD_MODES, MODELS
from .plot import read_csv, save

COLORS = {"fixed": "#527b9f", "cumulative": "#207758", "adaptive": "#a44c23"}


def plot_adaptive(plt, directory: Path, target: Path) -> None:
    predictions = read_csv(directory / "adaptive_predictions.csv")
    blocks = read_csv(directory / "adaptive_blocks.csv")
    summary = read_csv(directory / "adaptive_summary.csv")
    updates = read_csv(directory / "adaptive_updates.csv")
    order = dict.fromkeys((row["session"], row["block"]) for row in blocks)
    positions = {key: index for index, key in enumerate(order, 1)}

    fig, axes = plt.subplots(3, 1, figsize=(8, 7), sharex=True)
    for name in MODELS:
        rows = [row for row in updates if row["model"] == name]
        x = [positions.get((row["session"], row["block"]), 0) for row in rows]
        if name == "fixed":
            rows = rows * 2
            x = [0, len(positions)]
        for axis, key, label in zip(axes, ("idle_c", "rise_c", "tau_s"),
                                    ("Idle equilibrium (°C)", "Load rise (°C)", "Time constant (s)"), strict=True):
            axis.step(x, [float(row[key]) for row in rows], where="post", color=COLORS[name], label=name)
            axis.set_ylabel(label)
    axes[0].legend()
    axes[-1].set_xlabel("Completed evaluation block")
    save(plt, fig, target, "adaptive_coefficients.png")

    # Concatenate session time without connecting a forecast across block resets.
    session_lengths = defaultdict(float)
    for row in predictions:
        session = row["session"]
        session_lengths[session] = max(session_lengths[session], float(row["elapsed_s"]))
    offsets, elapsed = {}, 0.0
    for session, length in session_lengths.items():
        offsets[session] = elapsed
        elapsed += length + 10

    for mode in LOAD_MODES:
        rows_by_model = {
            name: [row for row in predictions if row["model"] == name and row["mode"] == mode]
            for name in MODELS
        }
        fig, (temperature_ax, damage_ax) = plt.subplots(2, 1, figsize=(10, 6), sharex=True)
        for name, rows in rows_by_model.items():
            segments = defaultdict(list)
            for row in rows:
                segments[row["session"], row["block"]].append(row)
            cumulative = 0.0
            time_points, damage = [], []
            for index, group in enumerate(segments.values()):
                x = [(offsets[row["session"]] + float(row["elapsed_s"])) / 60 for row in group]
                if name == MODELS[0]:
                    temperature_ax.plot(x, [float(row["observed_c"]) for row in group], color="#303640",
                                        label="Observed" if index == 0 else None)
                temperature_ax.plot(x, [float(row["predicted_c"]) for row in group], color=COLORS[name],
                                    label=name if index == 0 else None)
                for value, row in zip(x, group, strict=True):
                    cumulative += float(row["aging_error_s"])
                    time_points.append(value)
                    damage.append(cumulative)
            damage_ax.plot(time_points, damage, color=COLORS[name], label=name)
        for offset in list(offsets.values())[1:]:
            for axis in (temperature_ax, damage_ax):
                axis.axvline(offset / 60, linewidth=0.7, linestyle=":", color="#555555")
        temperature_ax.set(ylabel="CPU temperature (°C)", title=mode.replace("_", " ").title())
        temperature_ax.legend(ncols=4)
        damage_ax.axhline(0, linewidth=0.7, color="#555555")
        damage_ax.set(xlabel="Recorded session time (min)", ylabel="Cumulative aging error (eq. s)")
        save(plt, fig, target, f"adaptive_temperature_{mode}.png")

        fig, (error_ax, aging_ax) = plt.subplots(2, 1, figsize=(8, 6), sharex=True)
        for name in MODELS:
            rows = [row for row in blocks if row["model"] == name and row["mode"] == mode]
            x = [positions[(row["session"], row["block"])] for row in rows]
            error_ax.plot(x, [float(row["mae_c"]) for row in rows], marker=".", color=COLORS[name], label=name)
            aging_ax.plot(x, [float(row["abs_aging_error_s"]) for row in rows], marker=".", color=COLORS[name])
        error_ax.set(ylabel="MAE (°C)")
        error_ax.legend()
        aging_ax.set(xlabel="Evaluation block", ylabel="Absolute aging error (eq. s)")
        save(plt, fig, target, f"adaptive_block_errors_{mode}.png")

        fig, axes = plt.subplots(1, 2, figsize=(8, 4))
        for axis, key, label in zip(
            axes, ("mae_c", "block_abs_aging_error_s"),
            ("Temperature MAE (°C)", "Sum of block aging errors (eq. s)"), strict=True,
        ):
            labeled = set()
            for band, name_band in enumerate(("cool", "hot")):
                has_data = False
                for index, name in enumerate(MODELS):
                    row = next(row for row in summary if row["session"] == "0" and row["model"] == name
                               and row["mode"] == mode and row["regime"] == name_band)
                    x = band + (index - 1) * 0.2
                    if row[key]:
                        has_data = True
                        axis.bar(x, float(row[key]), width=0.19, color=COLORS[name],
                                 label=name if name not in labeled else None)
                        labeled.add(name)
                if not has_data:
                    axis.text(band, 0.02, "No data", transform=axis.get_xaxis_transform(), ha="center")
            axis.set_xlim(-0.5, 1.5)
            axis.set_xticks([0, 1], ["Cool", "Hot"])
            axis.set_ylabel(label)
        handles, labels = axes[0].get_legend_handles_labels()
        if handles:
            axes[0].legend(handles, labels)
        save(plt, fig, target, f"adaptive_temperature_bands_{mode}.png")
