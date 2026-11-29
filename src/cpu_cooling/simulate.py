"""Independent temperature-history and virtual cooling experiments."""

import csv
import hashlib
import json
from dataclasses import asdict, dataclass, replace
from itertools import product
from pathlib import Path

from .control import LIMIT_TOLERANCE_C, Policy, apply_limit
from .models import integrated_aging, weighted_cost
from .settings import Settings, load_settings, new_output
from .traces import read_samples, replay_loads

HISTORIES = {
    "constant": [(60, 3600)],
    "single_change": [(50, 1800), (70, 1800)],
    "repeated_changes": [(50, 300), (70, 300)] * 6,
}


@dataclass(frozen=True)
class Workload:
    name: str
    source: str
    loads: list[float]


def synthetic_workloads(seconds: int) -> list[Workload]:
    return [
        Workload("low", "synthetic", [0.10] * seconds),
        Workload("high", "synthetic", [0.90] * seconds),
        Workload("periodic", "synthetic", [0.10 if (t // 60) % 2 == 0 else 0.90 for t in range(seconds)]),
        Workload("spike", "synthetic", [1.0 if 300 <= t < 330 else 0.10 for t in range(seconds)]),
    ]


def chemistry(settings: Settings) -> tuple[list[dict], list[dict]]:
    summaries, intervals = [], []
    activations = dict.fromkeys([settings.aging.activation_ev, *settings.sensitivity.activation_ev])
    for activation in activations:
        aging = replace(settings.aging, activation_ev=activation)
        for name, segments in HISTORIES.items():
            elapsed = cumulative = temperature_sum = 0
            for temperature, seconds in segments:
                acceleration = aging.acceleration(temperature)
                damage = acceleration * seconds
                intervals.append({
                    "history": name, "activation_ev": activation, "start_s": elapsed,
                    "end_s": elapsed + seconds, "temperature_c": temperature, "af": acceleration,
                    "aging_start_s": cumulative, "aging_end_s": cumulative + damage,
                })
                elapsed += seconds
                cumulative += damage
                temperature_sum += temperature * seconds
            summaries.append({
                "history": name, "activation_ev": activation, "duration_s": elapsed,
                "mean_c": temperature_sum / elapsed, "aging_equivalent_s": cumulative,
            })
    return summaries, intervals


def run_policy(
    settings: Settings, workload: Workload, policy: Policy, run_id: str, group: str, keep_trace: bool = False,
) -> tuple[dict, list[dict]]:
    sim, thermal = settings.simulation, settings.thermal
    initial = current = peak = sim.initial_c
    damage = energy = integral = above = 0.0
    overrides = 0
    trace = []
    for second, load in enumerate(workload.loads):
        previous = current
        requested = policy.request(settings, previous, load)
        applied = apply_limit(settings, previous, load, requested)
        overrides += applied != requested
        response = thermal.response(load, applied, sim.ambient_c)
        current = response.temperature(previous, 1)
        peak = max(peak, current)
        integral += response.temperature_integral(previous, 1)
        above += response.time_above(previous, 1, sim.limit_c + LIMIT_TOLERANCE_C)
        damage += integrated_aging(settings.aging, response, previous, 1, sim.subdivisions)
        energy += thermal.fan_wh(applied, 1)
        if keep_trace:
            trace.append({
                "run_id": run_id, "scenario": workload.name, "start_s": second, "end_s": second + 1,
                "cpu_percent": 100 * load, "start_c": previous, "end_c": current,
                "requested_rpm_ratio": requested, "applied_rpm_ratio": applied,
                "aging_equivalent_s": damage, "fan_wh": energy,
            })
    seconds = len(workload.loads)
    reference_energy = thermal.fan_wh(1, seconds)
    summary = {
        "run_id": run_id, "group": group, "scenario": workload.name, "input_source": workload.source,
        "policy": policy.name, "fixed_rpm_ratio": policy.speed, "horizon_s": policy.horizon_s,
        "weight": policy.weight, "evaluation_weight": settings.control.evaluation_weight,
        "activation_ev": settings.aging.activation_ev,
        "ambient_c": sim.ambient_c, "fan_w_k": thermal.fan_w_k,
        "duration_s": seconds, "initial_c": initial, "limit_c": sim.limit_c,
        "mean_c": integral / seconds, "peak_c": peak, "aging_equivalent_s": damage,
        "fan_wh": energy, "cost": weighted_cost(
            damage / seconds, energy / reference_energy, settings.control.evaluation_weight,
        ),
        "limit_ok": peak <= sim.limit_c + LIMIT_TOLERANCE_C, "above_limit_s": above,
        "guard_overrides": overrides, "pareto_candidate": False,
    }
    return summary, trace


def mark_pareto(rows: list[dict]) -> None:
    feasible = [row for row in rows if row["limit_ok"]]
    for row in feasible:
        energy, damage = row["fan_wh"], row["aging_equivalent_s"]
        row["pareto_candidate"] = not any(
            other["fan_wh"] <= energy and other["aging_equivalent_s"] <= damage
            and (other["fan_wh"] < energy or other["aging_equivalent_s"] < damage)
            for other in feasible
        )


def match_energy(settings: Settings, workload: Workload, dynamic: dict) -> dict:
    control = settings.control
    ref = settings.thermal.fan_wh(1, len(workload.loads))
    requested = (dynamic["fan_wh"] / ref) ** (1 / 3)
    row = {
        "run_id": dynamic["run_id"], "scenario": workload.name, "policy": dynamic["policy"],
        "group": dynamic["group"], "horizon_s": dynamic["horizon_s"], "weight": dynamic["weight"],
        "target_fan_wh": dynamic["fan_wh"], "dynamic_aging_s": dynamic["aging_equivalent_s"],
        "requested_fixed_rpm_ratio": requested, "fixed_fan_wh": None,
        "relative_energy_difference": None, "fixed_aging_s": None, "fixed_peak_c": None,
        "fixed_guard_overrides": None, "fixed_limit_ok": None, "aging_difference_s": None,
        "status": "dynamic_above_limit",
    }
    if not dynamic["limit_ok"]:
        return row
    if requested < control.speeds[0] - 1e-10 or requested > control.speeds[-1] + 1e-10:
        row["status"] = "rpm_outside_range"
        return row
    speed = min(control.speeds[-1], max(control.speeds[0], requested))
    fixed, _ = run_policy(settings, workload, Policy("matched_fixed", speed=speed), "", "")
    difference = abs(fixed["fan_wh"] - dynamic["fan_wh"]) / dynamic["fan_wh"]
    row.update(
        fixed_fan_wh=fixed["fan_wh"], relative_energy_difference=difference,
        fixed_aging_s=fixed["aging_equivalent_s"], fixed_peak_c=fixed["peak_c"],
        fixed_guard_overrides=fixed["guard_overrides"], fixed_limit_ok=fixed["limit_ok"],
    )
    if not fixed["limit_ok"]:
        row["status"] = "fixed_above_limit"
    elif difference > control.energy_tolerance:
        row["status"] = "energy_difference"
    elif fixed["guard_overrides"]:
        row["status"] = "fixed_guard_changed_rpm"
    else:
        row["status"] = "matched"
        row["aging_difference_s"] = dynamic["aging_equivalent_s"] - fixed["aging_equivalent_s"]
    return row


def match_aging(settings: Settings, workload: Workload, dynamic: dict) -> dict:
    """Find an unmodified fixed speed with the same modeled aging."""
    target = dynamic["aging_equivalent_s"]
    row = {
        "run_id": dynamic["run_id"], "scenario": workload.name, "policy": dynamic["policy"],
        "horizon_s": dynamic["horizon_s"], "weight": dynamic["weight"],
        "target_aging_s": target, "dynamic_fan_wh": dynamic["fan_wh"],
        "fixed_rpm_ratio": None, "fixed_aging_s": None, "relative_aging_difference": None,
        "fixed_fan_wh": None, "fan_wh_difference": None, "status": "dynamic_above_limit",
    }
    if not dynamic["limit_ok"]:
        return row
    if target <= 0:
        row["status"] = "aging_underflow"
        return row
    # With temperatures at or above ambient and nonnegative heat, increasing
    # fan speed can only lower both the temperature trajectory and aging.
    if settings.simulation.initial_c < settings.simulation.ambient_c:
        row["status"] = "monotonicity_not_assumed"
        return row
    lower, upper = settings.control.speeds[0], settings.control.speeds[-1]

    def evaluate(speed):
        fixed, _ = run_policy(settings, workload, Policy("matched_fixed", speed=speed), "", "")
        return fixed

    def feasible(fixed):
        return fixed["limit_ok"] and not fixed["guard_overrides"]

    bottom, top = evaluate(lower), evaluate(upper)
    if not feasible(top):
        row["status"] = "no_feasible_fixed"
        return row
    if target < top["aging_equivalent_s"] / (1 + settings.control.aging_tolerance):
        row["status"] = "target_below_fixed_range"
        return row
    best = min(
        (fixed for fixed in (bottom, top) if feasible(fixed)),
        key=lambda fixed: abs(fixed["aging_equivalent_s"] - target),
    )
    for _ in range(20):
        speed = (lower + upper) / 2
        fixed = evaluate(speed)
        valid = feasible(fixed)
        damage = fixed["aging_equivalent_s"]
        if valid and abs(damage - target) < abs(best["aging_equivalent_s"] - target):
            best = fixed
        if not valid or damage > target:
            lower = speed
        else:
            upper = speed
        if abs(best["aging_equivalent_s"] - target) <= 1e-9 * target:
            break
    difference = abs(best["aging_equivalent_s"] - target) / target
    row.update(
        fixed_rpm_ratio=best["fixed_rpm_ratio"], fixed_aging_s=best["aging_equivalent_s"],
        fixed_fan_wh=best["fan_wh"], relative_aging_difference=difference,
    )
    if difference <= settings.control.aging_tolerance:
        row["status"] = "matched"
        row["fan_wh_difference"] = dynamic["fan_wh"] - best["fan_wh"]
    else:
        row["status"] = "target_outside_feasible_fixed_range"
    return row


def comparison_policies(settings: Settings) -> list[Policy]:
    control = settings.control
    return [
        *(Policy("fixed", speed=speed) for speed in control.speeds),
        Policy("temperature"),
        *(Policy("predictive", horizon_s=horizon, weight=control.weight) for horizon in control.horizons_s),
    ]


def sensitivity_cases(settings: Settings):
    aging, sim, thermal, sweep = settings.aging, settings.simulation, settings.thermal, settings.sensitivity
    for value in sweep.activation_ev:
        if value != aging.activation_ev:
            yield "activation", replace(settings, aging=replace(aging, activation_ev=value)), settings.control.weight
    for value in sweep.ambient_c:
        if value != sim.ambient_c:
            yield "ambient", replace(settings, simulation=replace(sim, ambient_c=value)), settings.control.weight
    for factor in sweep.fan_factors:
        if factor != 1:
            yield "fan_conductance", replace(settings, thermal=replace(thermal, fan_w_k=thermal.fan_w_k * factor)), settings.control.weight
    for activation, weight in product(sweep.activation_ev, sweep.weights):
        yield "activation_weight", replace(settings, aging=replace(aging, activation_ev=activation)), weight


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def simulate(
    config: Path, out: Path, chemistry_only: bool, integration_s: float | None,
    replay: Path | None, replay_source: str, replay_interval_s: float,
) -> None:
    content = config.read_bytes()
    if integration_s is not None:
        if not 0.01 <= integration_s <= 1 or abs(round(1 / integration_s) * integration_s - 1) > 1e-9:
            raise ValueError("integration step must evenly divide one second")
    settings = load_settings(content)
    if integration_s is not None:
        settings = replace(settings, simulation=replace(settings.simulation, integration_s=integration_s))
    seconds = settings.simulation.duration_s
    metadata = {
        "mode": "chemistry" if chemistry_only else "virtual_cooling_and_chemistry",
        "settings": asdict(settings),
        "config_sha256": hashlib.sha256(content).hexdigest(),
        "virtual_thermal_parameters": "assumed",
        "chemistry_temperature_histories": "synthetic",
        "replay": None,
    }
    workloads = synthetic_workloads(seconds)
    if replay is not None:
        start, loads = replay_loads(read_samples(replay), replay_interval_s, seconds)
        workloads.append(Workload(f"{replay_source}_replay", replay_source, loads))
        metadata["replay"] = {
            "file": replay.name, "source": replay_source, "start_elapsed_s": start,
            "sha256": hashlib.sha256(replay.read_bytes()).hexdigest(), "expected_interval_s": replay_interval_s,
        }
    new_output(out)
    (out / "config.toml").write_bytes(content)
    (out / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    chemical_summary, chemical_intervals = chemistry(settings)
    write_csv(out / "chemistry_summary.csv", chemical_summary)
    write_csv(out / "chemistry_intervals.csv", chemical_intervals)
    if chemistry_only:
        from .report import write_chemistry_report
        write_chemistry_report(out, chemical_summary, settings.aging.activation_ev)
        return
    summaries, traces, matches, aging_matches = [], [], [], []
    for workload in workloads:
        base_rows = []
        for policy in comparison_policies(settings):
            run_id = f"run-{len(summaries) + 1:04}"
            row, trace = run_policy(settings, workload, policy, run_id, "base", keep_trace=True)
            summaries.append(row)
            base_rows.append(row)
            traces.extend(trace)
            if policy.speed is None:
                matches.append(match_energy(settings, workload, row))
                aging_matches.append(match_aging(settings, workload, row))
        mark_pareto(base_rows)
        for group, altered, weight in sensitivity_cases(settings):
            horizon = altered.control.horizon_s
            policies = [Policy("predictive", horizon_s=horizon, weight=weight)]
            if group != "activation_weight":
                policies = [
                    Policy("fixed", speed=altered.control.baseline_speed), Policy("temperature"), *policies,
                ]
            for policy in policies:
                run_id = f"run-{len(summaries) + 1:04}"
                row, _ = run_policy(altered, workload, policy, run_id, group)
                summaries.append(row)
                if policy.speed is None:
                    matches.append(match_energy(altered, workload, row))
    write_csv(out / "cooling_summary.csv", summaries)
    write_csv(out / "cooling_timeseries.csv", traces)
    write_csv(out / "equal_energy.csv", matches)
    write_csv(out / "equal_aging.csv", aging_matches)
    from .report import write_report
    write_report(out, chemical_summary, summaries, matches, settings, aging_matches)
