"""Read timestamped CPU load and temperature, preserving gaps."""

import csv
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from .models import KELVIN_OFFSET


@dataclass(frozen=True)
class Sample:
    elapsed_s: float
    load: float | None
    temperature_c: float | None


def read_samples(path: Path, require_temperature: bool = False) -> list[Sample]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        required = {"elapsed_s", "cpu_percent"}
        if require_temperature:
            required.add("cpu_temp_c")
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError(f"{path}: expected CSV columns {', '.join(sorted(required))}")
        samples = []
        for row in reader:
            try:
                elapsed = float(row["elapsed_s"])
                load = float(row["cpu_percent"]) / 100 if row.get("cpu_percent") else None
                temperature = float(row["cpu_temp_c"]) if row.get("cpu_temp_c") else None
                if (
                    not isfinite(elapsed) or elapsed < 0
                    or (samples and elapsed <= samples[-1].elapsed_s)
                    or (load is not None and not 0 <= load <= 1)
                    or (temperature is not None and (
                        not isfinite(temperature) or temperature <= -KELVIN_OFFSET
                    ))
                ):
                    raise ValueError("invalid time, CPU utilization, or temperature")
            except (TypeError, ValueError) as error:
                raise ValueError(f"{path}:{reader.line_num}: {error}") from error
            samples.append(Sample(elapsed, load, temperature))
    return samples


def contiguous_segments(
    samples: list[Sample], expected_interval_s: float, require_temperature: bool = False
) -> list[list[Sample]]:
    if not isfinite(expected_interval_s) or expected_interval_s <= 0:
        raise ValueError("expected sample interval must be positive")
    segments = []
    current: list[Sample] = []
    for sample in samples:
        usable_temperature = not require_temperature or sample.temperature_c is not None
        if current:
            gap = sample.elapsed_s - current[-1].elapsed_s
            if gap > 2 * expected_interval_s or sample.load is None or not usable_temperature:
                if len(current) >= 2:
                    segments.append(current)
                current = []
        if usable_temperature:
            current.append(sample)
    if len(current) >= 2:
        segments.append(current)
    return segments


def replay_loads(samples: list[Sample], expected_interval_s: float, seconds: int) -> tuple[float, list[float]]:
    """Average recorded interval loads into one-second simulation bins."""
    for segment in contiguous_segments(samples, expected_interval_s):
        start = segment[0].elapsed_s
        if segment[-1].elapsed_s < start + seconds:
            continue
        loads = []
        index = 1
        for second in range(seconds):
            cursor = start + second
            end = cursor + 1
            weighted = 0.0
            while cursor < end:
                sample = segment[index]
                stop = min(end, sample.elapsed_s)
                assert sample.load is not None
                weighted += (stop - cursor) * sample.load
                cursor = stop
                if cursor == sample.elapsed_s:
                    index += 1
            loads.append(max(0.0, min(1.0, weighted)))
        return start, loads
    raise ValueError(f"replay needs {seconds} contiguous seconds of CPU utilization")
