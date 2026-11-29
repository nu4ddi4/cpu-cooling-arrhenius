"""Read-only Ubuntu telemetry collection."""

import csv
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path

from .models import KELVIN_OFFSET

FIELDS = (
    "timestamp_utc", "elapsed_s", "cpu_percent", "cpu_temp_c",
    "cpu_package_power_w", "fan_rpm", "ambient_c",
)


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def read_int(path: Path) -> int | None:
    value = read_text(path)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Sensor:
    path: Path
    name: str
    unit: str

    def value(self, scale: float = 1) -> float | None:
        raw = read_int(self.path)
        return None if raw is None else raw / scale

    def description(self) -> dict:
        return {"path": str(self.path), "name": self.name, "native_unit": self.unit}


@dataclass(frozen=True)
class Sensors:
    temperature: Sensor | None
    fan: Sensor | None
    energy: Sensor | None
    energy_range_uj: int | None
    package_found: bool


def discover(hwmon: Path = Path("/sys/class/hwmon"), powercap: Path = Path("/sys/class/powercap")) -> Sensors:
    temperatures = []
    fans = []
    for device in sorted(hwmon.glob("hwmon*")):
        driver = read_text(device / "name")
        for path in sorted(device.glob("*_input")):
            channel = path.name.removesuffix("_input")
            label = read_text(device / f"{channel}_label") or channel
            sensor_name = f"{driver or 'hwmon'}:{label}"
            if channel.startswith("temp") and driver in {"k10temp", "coretemp", "zenpower", "cpu_thermal"}:
                if read_int(path) is not None:
                    priority = 0 if label == "Tdie" or label.startswith("Package id") else 1
                    temperatures.append((priority, Sensor(path, sensor_name, "milli-C")))
            elif channel.startswith("fan") and read_int(path) is not None:
                fans.append(("cpu" not in label.lower(), Sensor(path, sensor_name, "RPM")))
    package_found = False
    energy = None
    energy_range = None
    for name_file in sorted(powercap.glob("*/name")):
        name = read_text(name_file)
        if not name or not re.fullmatch(r"package(?:-\d+)?", name):
            continue
        package_found = True
        counter = name_file.with_name("energy_uj")
        if read_int(counter) is not None:
            energy = Sensor(counter, name, "microjoule")
            energy_range = read_int(name_file.with_name("max_energy_range_uj"))
            break
    temperature = min(temperatures, key=lambda item: item[0])[1] if temperatures else None
    fan = min(fans, key=lambda item: item[0])[1] if fans else None
    return Sensors(temperature, fan, energy, energy_range, package_found)


def cpu_counters(proc_stat: Path) -> tuple[int, ...] | None:
    content = read_text(proc_stat)
    if not content:
        return None
    first = content.splitlines()[0].split()
    if len(first) < 9 or first[0] != "cpu":
        return None
    try:
        return tuple(int(value) for value in first[1:9])  # Guest is already counted.
    except ValueError:
        return None


def cpu_usage(previous: tuple[int, ...] | None, current: tuple[int, ...] | None) -> float | None:
    if previous is None or current is None:
        return None
    delta = [new - old for old, new in zip(previous, current, strict=True)]
    total = sum(delta)
    if total <= 0 or any(value < 0 for value in delta):
        return None
    return 100 * (total - delta[3] - delta[4]) / total


def package_power(previous: int | None, current: int | None, maximum: int | None, seconds: float) -> float | None:
    if previous is None or current is None or min(previous, current) < 0 or seconds <= 0:
        return None
    change = current - previous
    if change < 0:
        # A counter reset cannot always be distinguished from a wrap. Require
        # the readings to straddle the ends of a known range before correcting.
        if not maximum or not (0.75 * maximum <= previous <= maximum and current <= 0.25 * maximum):
            return None
        change += maximum
    return change / seconds / 1_000_000


def collect(output: Path, interval_s: float, duration_s: float, ambient_c: float | None) -> int:
    if not all(isfinite(value) and value > 0 for value in (interval_s, duration_s)):
        raise ValueError("interval and duration must be positive and finite")
    if ambient_c is not None and (not isfinite(ambient_c) or ambient_c <= -KELVIN_OFFSET):
        raise ValueError("invalid ambient temperature")
    sensors = discover()
    metadata_path = output.with_suffix(output.suffix + ".json")
    if output.exists() or metadata_path.exists():
        raise FileExistsError(f"collection destination already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = {
        "source": "observed",
        "interval_s": interval_s,
        "duration_s": duration_s,
        "cpu_percent": {"path": "/proc/stat", "origin": "calculated from observed counters"},
        "cpu_temp_c": {
            "origin": "observed" if sensors.temperature else "missing",
            "sensor": sensors.temperature.description() if sensors.temperature else None,
        },
        "cpu_package_power_w": {
            "origin": "calculated from observed counters" if sensors.energy else "missing",
            "sensor": sensors.energy.description() if sensors.energy else None,
            "package_zone_found": sensors.package_found,
            "counter_range_uj": sensors.energy_range_uj,
        },
        "fan_rpm": {"origin": "observed" if sensors.fan else "missing",
                    "sensor": sensors.fan.description() if sensors.fan else None},
        "ambient_c": {"origin": "manual thermometer" if ambient_c is not None else "missing",
                      "manual_reading_c": ambient_c},
    }
    with metadata_path.open("x", encoding="utf-8") as file:
        json.dump(metadata, file, indent=2)
    with output.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        start = time.monotonic()
        previous_time = start
        previous_cpu = previous_energy = None
        scheduled_s = 0.0
        rows = 0
        while True:
            time.sleep(max(0, start + scheduled_s - time.monotonic()))
            now = time.monotonic()
            current_cpu = cpu_counters(Path("/proc/stat"))
            current_energy = read_int(sensors.energy.path) if sensors.energy else None
            writer.writerow({
                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "elapsed_s": f"{now - start if rows else 0:.9f}",
                "cpu_percent": cpu_usage(previous_cpu, current_cpu),
                "cpu_temp_c": sensors.temperature.value(1000) if sensors.temperature else None,
                "cpu_package_power_w": package_power(
                    previous_energy, current_energy, sensors.energy_range_uj, now - previous_time,
                ),
                "fan_rpm": sensors.fan.value() if sensors.fan else None,
                "ambient_c": ambient_c,
            })
            file.flush()
            rows += 1
            if scheduled_s >= duration_s:
                return rows
            previous_cpu, previous_energy, previous_time = current_cpu, current_energy, now
            # Skip missed deadlines instead of writing a burst of artificial intervals.
            missed = int((now - start) / interval_s)
            scheduled_s = min(duration_s, max(scheduled_s + interval_s, (missed + 1) * interval_s))
