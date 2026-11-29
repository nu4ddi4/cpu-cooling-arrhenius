"""An on-demand forecast from current, read-only Linux measurements."""

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep

from .adaptive import MODELS
from .calibrate import EffectiveModel
from .collect import cpu_counters, cpu_usage, discover
from .models import Aging
from .settings import new_output


def forecast(directory: Path, seconds: int, out: Path) -> None:
    if not 1 <= seconds <= 600:
        raise ValueError("forecast horizon must be between 1 and 600 seconds")
    if out.exists():
        raise FileExistsError(f"forecast destination already exists: {out}")
    config = json.loads((directory / "adaptive_run.json").read_bytes())
    aging = Aging(**config["aging"])
    with (directory / "adaptive_updates.csv").open(newline="", encoding="utf-8") as file:
        latest = {row["model"]: row for row in csv.DictReader(file)}
    if set(latest) != set(MODELS):
        raise ValueError("adaptive result must contain all three temperature models")
    stat = Path("/proc/stat")
    sensor = discover().temperature
    if sensor is None:
        raise ValueError("no readable CPU temperature sensor")
    previous = cpu_counters(stat)
    start = monotonic()
    sleep(1)
    percent = cpu_usage(previous, cpu_counters(stat))
    observed_interval = monotonic() - start
    observed = sensor.value(1000)
    observed_at = datetime.now(timezone.utc)
    options = config["options"]
    if percent is None or observed is None or not options["sensor_min_c"] <= observed <= options["sensor_max_c"]:
        raise ValueError("CPU usage or temperature is unavailable")
    if any(datetime.fromisoformat(row["as_of_utc"]) > observed_at for row in latest.values()):
        raise ValueError("calibrated model is newer than the current observation")
    rows = []
    for name in MODELS:
        row = latest[name]
        model = EffectiveModel(float(row["idle_c"]), float(row["rise_c"]), float(row["tau_s"]))
        previous_af = aging.acceleration(observed)
        cumulative = 0.0
        for second in range(seconds + 1):
            predicted = model.advance(observed, percent / 100, second)
            af = aging.acceleration(predicted)
            if second:
                cumulative += (previous_af + af) / 2
            rows.append({
                "model": name, "forecast_s": second, "predicted_c": predicted,
                "aging_equivalent_s": cumulative, "model_as_of_utc": row["as_of_utc"],
            })
            previous_af = af
    new_output(out)
    with (out / "forecast.csv").open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out / "forecast.json").write_text(json.dumps({
        "observed_utc": observed_at.isoformat(), "temperature_sensor": sensor.name,
        "initial_c": observed, "cpu_percent": percent, "load_observation_s": observed_interval,
        "assumption": "CPU utilization observed just before the forecast stays constant",
        "aging": config["aging"],
    }, indent=2) + "\n", encoding="utf-8")
