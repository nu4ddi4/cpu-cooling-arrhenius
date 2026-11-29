"""Fit and independently validate an effective temperature response."""

import csv
import hashlib
import json
from dataclasses import asdict, dataclass
from math import exp, expm1, inf, sqrt
from pathlib import Path

from .settings import new_output
from .traces import Sample, contiguous_segments, read_samples


@dataclass(frozen=True)
class EffectiveModel:
    idle_c: float
    rise_c: float
    tau_s: float


def fit(sessions: list[list[Sample]]) -> EffectiveModel:
    # For a fixed time constant the predicted trajectory is linear in the
    # two equilibrium parameters, even when the input changes each interval.
    best_error = inf
    best = None
    for index in range(161):
        tau = 600 ** (index / 160)
        aa = ab = bb = ay = by = yy = 0.0
        for samples in sessions:
            assert samples[0].temperature_c is not None
            history = samples[0].temperature_c
            a = b = 0.0
            for left, right in zip(samples, samples[1:]):
                assert right.load is not None and right.temperature_c is not None
                exponent = -(right.elapsed_s - left.elapsed_s) / tau
                decay, gain = exp(exponent), -expm1(exponent)
                history *= decay
                a = a * decay + gain
                b = b * decay + gain * right.load
                y = right.temperature_c - history
                aa += a * a
                ab += a * b
                bb += b * b
                ay += a * y
                by += b * y
                yy += y * y
        determinant = aa * bb - ab * ab
        if determinant <= 1e-12 * aa * bb:
            continue
        rise = max(0.0, (aa * by - ab * ay) / determinant)
        idle = (ay - ab * rise) / aa
        error = yy - 2 * (idle * ay + rise * by) + idle**2 * aa + 2 * idle * rise * ab + rise**2 * bb
        if error < best_error:
            best, best_error = EffectiveModel(idle, rise, tau), error
    if best is None:
        raise ValueError("training sessions do not have enough usable variation in CPU utilization")
    return best


def validation_rows(model: EffectiveModel, segments: list[list[Sample]]) -> list[dict]:
    rows = []
    for segment_id, samples in enumerate(segments, 1):
        first = samples[0]
        assert first.temperature_c is not None
        prediction = baseline = first.temperature_c
        for index, sample in enumerate(samples):
            if index:
                assert sample.load is not None
                step = sample.elapsed_s - samples[index - 1].elapsed_s
                equilibrium = model.idle_c + model.rise_c * sample.load
                prediction += (equilibrium - prediction) * -expm1(-step / model.tau_s)
            rows.append({
                "segment": segment_id, "elapsed_s": sample.elapsed_s,
                "observed_c": sample.temperature_c, "predicted_c": prediction,
                "baseline_c": baseline, "used_in_error": bool(index),
            })
    return rows


def metrics(rows: list[dict], column: str) -> dict:
    errors = [row[column] - row["observed_c"] for row in rows if row["used_in_error"]]
    return {
        "mae_c": sum(abs(error) for error in errors) / len(errors),
        "rmse_c": sqrt(sum(error**2 for error in errors) / len(errors)),
        "peak_error_c": max(row[column] for row in rows) - max(row["observed_c"] for row in rows),
    }


def calibrate(training: list[Path], holdout: Path, expected_interval_s: float, out: Path) -> None:
    if len(training) != 2:
        raise ValueError("provide two training sessions and one holdout")
    paths = [*training, holdout]
    hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
    if len(set(hashes)) != len(paths):
        raise ValueError("provide three distinct sessions, including an independent holdout")
    sessions = [
        contiguous_segments(read_samples(path, require_temperature=True), expected_interval_s, True)
        for path in paths
    ]
    if any(not segments for segments in sessions):
        raise ValueError("each session needs a contiguous interval with both load and temperature")
    model = fit([segment for session in sessions[:-1] for segment in session])
    rows = validation_rows(model, sessions[-1])
    report = {
        "scope": "observed temperature trend only",
        "model": asdict(model),
        "tau_at_search_boundary": model.tau_s in (1, 600),
        "expected_interval_s": expected_interval_s,
        "files": [
            {"file": path.name, "sha256": digest, "role": "holdout" if index == 2 else "training"}
            for index, (path, digest) in enumerate(zip(paths, hashes, strict=True))
        ],
        "holdout_scored_samples": sum(row["used_in_error"] for row in rows),
        "holdout_segments": len(sessions[-1]),
        "temperature_model": metrics(rows, "predicted_c"),
        "constant_temperature_baseline": metrics(rows, "baseline_c"),
    }
    new_output(out)
    (out / "temperature_validation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    with (out / "temperature_validation.csv").open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
