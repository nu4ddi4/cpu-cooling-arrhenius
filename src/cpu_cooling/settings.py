"""Load and check reproducible experiment settings."""

import tomllib
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from .models import Aging, KELVIN_OFFSET, Thermal


@dataclass(frozen=True)
class Simulation:
    duration_s: int
    integration_s: float
    initial_c: float
    ambient_c: float
    limit_c: float

    @property
    def subdivisions(self) -> int:
        return round(1 / self.integration_s)


@dataclass(frozen=True)
class Control:
    speeds: list[float]
    thresholds_c: list[float]
    baseline_speed: float
    horizon_s: int
    horizons_s: list[int]
    weight: float
    evaluation_weight: float
    energy_tolerance: float
    aging_tolerance: float = 0.01


@dataclass(frozen=True)
class Sensitivity:
    activation_ev: list[float]
    ambient_c: list[float]
    fan_factors: list[float]
    weights: list[float]


@dataclass(frozen=True)
class Settings:
    simulation: Simulation
    thermal: Thermal
    aging: Aging
    control: Control
    sensitivity: Sensitivity


def load_settings(content: bytes) -> Settings:
    data = tomllib.loads(content.decode("utf-8"))
    try:
        settings = Settings(
            simulation=Simulation(**data["simulation"]),
            thermal=Thermal(**data["thermal"]),
            aging=Aging(**data["aging"]),
            control=Control(**data["control"]),
            sensitivity=Sensitivity(**data["sensitivity"]),
        )
        validate(settings)
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError(f"invalid configuration: {error}") from error
    return settings


def validate(settings: Settings) -> None:
    sim, thermal, aging = settings.simulation, settings.thermal, settings.aging
    control, sweep = settings.control, settings.sensitivity
    if type(sim.duration_s) is not int or sim.duration_s <= 0:
        raise ValueError("duration_s must be a positive integer")
    if (
        not isfinite(sim.integration_s)
        or not 0.01 <= sim.integration_s <= 1
        or abs(sim.subdivisions * sim.integration_s - 1) > 1e-9
    ):
        raise ValueError("integration_s must divide one second, for example 1.0 or 0.5")
    temperatures = [
        sim.initial_c, sim.ambient_c, sim.limit_c, aging.reference_c,
        *control.thresholds_c, *sweep.ambient_c,
    ]
    if any(not isfinite(value) or value <= -KELVIN_OFFSET for value in temperatures):
        raise ValueError("all temperatures must be finite and above absolute zero")
    positive = [
        thermal.capacity_j_k, thermal.passive_w_k, thermal.fan_max_w, aging.activation_ev,
        *sweep.activation_ev, *sweep.fan_factors,
    ]
    nonnegative = [thermal.fan_w_k, thermal.idle_w, thermal.load_w]
    if any(not isfinite(value) or value <= 0 for value in positive) or any(
        not isfinite(value) or value < 0 for value in nonnegative
    ):
        raise ValueError("invalid thermal or aging parameter")
    speeds = control.speeds
    if (
        not speeds
        or speeds != sorted(set(speeds))
        or not 0 < speeds[0] <= speeds[-1] == 1
        or control.baseline_speed not in speeds
        or any(not isfinite(speed) for speed in speeds)
        or len(control.thresholds_c) != len(speeds) - 1
        or control.thresholds_c != sorted(set(control.thresholds_c))
    ):
        raise ValueError("control speeds must increase to 1 and have matching thresholds")
    horizons = control.horizons_s
    if (
        not horizons
        or any(type(value) is not int or value <= 0 for value in horizons)
        or len(set(horizons)) != len(horizons)
        or type(control.horizon_s) is not int
        or control.horizon_s not in horizons
    ):
        raise ValueError("prediction horizons must be unique positive integer seconds")
    weights = [
        control.weight, control.evaluation_weight, control.energy_tolerance,
        control.aging_tolerance, *sweep.weights,
    ]
    if any(not 0 <= value <= 1 for value in weights):
        raise ValueError("weights and matching tolerances must be between 0 and 1")


def new_output(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=False)
