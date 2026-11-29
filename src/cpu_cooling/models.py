"""Thermal, Arrhenius, and fan calculations with explicit units."""

from dataclasses import dataclass
from math import exp, expm1, log

KELVIN_OFFSET = 273.15
BOLTZMANN_EV_K = 8.6173e-5


@dataclass(frozen=True)
class Aging:
    reference_c: float
    activation_ev: float

    def acceleration(self, temperature_c: float) -> float:
        kelvin = temperature_c + KELVIN_OFFSET
        if kelvin <= 0:
            raise ValueError("temperature must be above absolute zero")
        reference_k = self.reference_c + KELVIN_OFFSET
        return exp(self.activation_ev / BOLTZMANN_EV_K * (1 / reference_k - 1 / kelvin))


@dataclass(frozen=True)
class Thermal:
    capacity_j_k: float
    passive_w_k: float
    fan_w_k: float
    idle_w: float
    load_w: float
    fan_max_w: float

    def response(self, load: float, speed: float, ambient_c: float) -> "Response":
        conductance = self.passive_w_k + self.fan_w_k * speed
        heat_w = self.idle_w + self.load_w * load
        return Response(ambient_c + heat_w / conductance, self.capacity_j_k / conductance)

    def fan_wh(self, speed: float, seconds: float) -> float:
        return self.fan_max_w * speed**3 * seconds / 3600


@dataclass(frozen=True)
class Response:
    equilibrium_c: float
    tau_s: float

    def temperature(self, initial_c: float, seconds: float) -> float:
        return initial_c + (self.equilibrium_c - initial_c) * -expm1(-seconds / self.tau_s)

    def temperature_integral(self, initial_c: float, seconds: float) -> float:
        return (
            self.equilibrium_c * seconds
            + (initial_c - self.equilibrium_c) * self.tau_s * -expm1(-seconds / self.tau_s)
        )

    def time_above(self, initial_c: float, seconds: float, limit_c: float) -> float:
        final_c = self.temperature(initial_c, seconds)
        if min(initial_c, final_c) > limit_c:
            return seconds
        if max(initial_c, final_c) <= limit_c:
            return 0.0
        fraction = (limit_c - self.equilibrium_c) / (initial_c - self.equilibrium_c)
        crossing_s = max(0.0, min(seconds, -self.tau_s * log(fraction)))
        return crossing_s if initial_c > limit_c else seconds - crossing_s


def integrated_aging(
    aging: Aging, response: Response, initial_c: float, seconds: int, subdivisions: int
) -> float:
    interval_s = 1 / subdivisions
    previous = aging.acceleration(initial_c)
    total = 0.0
    for index in range(1, seconds * subdivisions + 1):
        current = aging.acceleration(response.temperature(initial_c, index * interval_s))
        total += (previous + current) * interval_s / 2
        previous = current
    return total


def weighted_cost(aging_fraction: float, energy_fraction: float, weight: float) -> float:
    return weight * aging_fraction + (1 - weight) * energy_fraction
