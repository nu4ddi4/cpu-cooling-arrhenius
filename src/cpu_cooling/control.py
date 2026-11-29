"""Virtual fan controller choices and the shared temperature guard."""

from bisect import bisect_right
from dataclasses import dataclass
from math import isclose

from .models import integrated_aging, weighted_cost
from .settings import Settings

LIMIT_TOLERANCE_C = 1e-9


@dataclass(frozen=True)
class Policy:
    name: str
    speed: float | None = None
    horizon_s: int | None = None
    weight: float | None = None

    def request(self, settings: Settings, celsius: float, load: float) -> float:
        control = settings.control
        if self.speed is not None:
            return self.speed
        if self.horizon_s is None:
            return control.speeds[bisect_right(control.thresholds_c, celsius)]
        assert self.weight is not None
        sim = settings.simulation
        best_speed, best_cost = control.speeds[-1], float("inf")
        for speed in control.speeds:
            response = settings.thermal.response(load, speed, sim.ambient_c)
            final = response.temperature(celsius, self.horizon_s)
            if max(celsius, final) > sim.limit_c + LIMIT_TOLERANCE_C:
                continue
            aging_fraction = 0.0
            if self.weight:
                aging_fraction = integrated_aging(
                    settings.aging, response, celsius, self.horizon_s, sim.subdivisions,
                ) / self.horizon_s
            cost = weighted_cost(aging_fraction, speed**3, self.weight)
            if cost < best_cost and not isclose(cost, best_cost, rel_tol=1e-12, abs_tol=1e-12):
                best_speed, best_cost = speed, cost
        return best_speed


def apply_limit(settings: Settings, celsius: float, load: float, requested: float) -> float:
    sim, thermal = settings.simulation, settings.thermal
    candidates = [requested, *(speed for speed in settings.control.speeds if speed > requested)]
    for speed in candidates:
        end_c = thermal.response(load, speed, sim.ambient_c).temperature(celsius, 1)
        if end_c <= sim.limit_c + LIMIT_TOLERANCE_C:
            return speed
    return settings.control.speeds[-1]
