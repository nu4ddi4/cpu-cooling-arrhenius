"""Chronological comparisons of effective models on recorded CPU sessions."""

import csv
import hashlib
import io
import json
import tomllib
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from math import isfinite, isclose, sqrt
from pathlib import Path
from time import perf_counter

from .calibrate import EffectiveModel, FitBounds, fit
from .models import Aging, KELVIN_OFFSET
from .settings import new_output
from .traces import Sample

MODELS = ("fixed", "cumulative", "adaptive")
LOAD_MODES = ("observed_load", "persisted_load")


@dataclass(frozen=True)
class Options:
    block_s: float
    expected_interval_s: float
    cumulative_sessions: int
    recent_sessions: int
    half_life_s: float
    minimum_training_s: float
    minimum_load_span: float
    idle_min_c: float
    full_load_max_c: float
    tau_min_s: float
    tau_max_s: float
    sensor_min_c: float
    sensor_max_c: float
    hot_c: float

    @property
    def bounds(self) -> FitBounds:
        return FitBounds(self.idle_min_c, self.full_load_max_c, self.tau_min_s, self.tau_max_s)


def load_options(content: bytes) -> tuple[Options, Aging]:
    try:
        data = tomllib.loads(content.decode("utf-8"))
        options = Options(**data["adaptive"])
        aging = Aging(**data["aging"])
        if not all(isfinite(value) for value in [*asdict(options).values(), *asdict(aging).values()]):
            raise ValueError("settings must be finite")
        if not (
            0 < options.expected_interval_s <= options.block_s
            and options.half_life_s > 0 and options.minimum_training_s > 0
            and 0 < options.minimum_load_span <= 1
            and -KELVIN_OFFSET < options.sensor_min_c < options.hot_c < options.sensor_max_c
            and options.sensor_min_c <= options.idle_min_c < options.full_load_max_c <= options.sensor_max_c
            and 0 < options.tau_min_s < options.tau_max_s
            and type(options.cumulative_sessions) is int and options.cumulative_sessions >= 0
            and type(options.recent_sessions) is int and options.recent_sessions >= 1
            and aging.reference_c > -KELVIN_OFFSET and aging.activation_ev > 0
        ):
            raise ValueError("invalid adaptive, sensor, or aging ranges")
    except (TypeError, KeyError) as error:
        raise ValueError(f"invalid adaptive configuration: {error}") from error
    return options, aging


@dataclass(frozen=True)
class Point:
    sample: Sample
    utc: datetime


@dataclass(frozen=True)
class Block:
    session: int
    points: list[Point]

    @property
    def duration(self) -> float:
        return self.points[-1].sample.elapsed_s - self.points[0].sample.elapsed_s


@dataclass(frozen=True)
class Session:
    filename: str
    digest: str
    start: datetime
    end: datetime
    blocks: list[Block]
    quality: dict


def _measurement(raw: str | None, low: float, high: float) -> float | None:
    try:
        value = float(raw) if raw else None
    except ValueError:
        return None
    return value if value is not None and low <= value <= high else None


def read_session(path: Path, index: int, options: Options) -> Session:
    content = path.read_bytes()
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    fields = {"timestamp_utc", "elapsed_s", "cpu_percent", "cpu_temp_c"}
    if not fields.issubset(reader.fieldnames or ()):
        raise ValueError(f"{path}: adaptive calibration requires {', '.join(sorted(fields))}")
    quality = dict(samples=0, missing_load=0, invalid_load=0, missing_temperature=0,
                   invalid_temperature=0, gaps=0, unused_intervals=0)
    blocks, current = [], []
    first = last = None
    for row in reader:
        try:
            utc = datetime.fromisoformat(row["timestamp_utc"])
            elapsed = float(row["elapsed_s"])
            if utc.utcoffset() is None or not isfinite(elapsed) or elapsed < 0:
                raise ValueError("invalid timestamp or elapsed time")
            utc = utc.astimezone(timezone.utc)
            if last and (elapsed <= last.sample.elapsed_s or utc <= last.utc):
                raise ValueError("timestamps and elapsed time must advance")
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"{path}:{reader.line_num}: {error}") from error
        temperature = _measurement(row["cpu_temp_c"], options.sensor_min_c, options.sensor_max_c)
        percent = _measurement(row["cpu_percent"], 0, 100)
        point = Point(Sample(elapsed, None if percent is None else percent / 100, temperature), utc)
        quality["samples"] += 1
        if percent is None:
            quality["invalid_load" if row["cpu_percent"] else "missing_load"] += 1
        if temperature is None:
            quality["invalid_temperature" if row["cpu_temp_c"] else "missing_temperature"] += 1
        if last:
            gap = elapsed - last.sample.elapsed_s > 2 * options.expected_interval_s
            quality["gaps"] += gap
            if gap or not current or percent is None or temperature is None:
                quality["unused_intervals"] += 1
                if len(current) > 1:
                    blocks.append(Block(index, current))
                current = []
        if temperature is not None:
            current.append(point)
            if elapsed - current[0].sample.elapsed_s >= options.block_s - 0.001:
                blocks.append(Block(index, current))
                current = [point]
        first = first or point
        last = point
    if len(current) > 1:
        blocks.append(Block(index, current))
    if first is None or last is None:
        raise ValueError(f"{path}: empty CSV")
    quality["scored_intervals"] = sum(len(block.points) - 1 for block in blocks)
    return Session(path.name, hashlib.sha256(content).hexdigest(), first.utc, last.utc, blocks, quality)


def _quantile(entries: list[tuple[float, float]], fraction: float) -> float:
    target = sum(weight for _, weight in entries) * fraction
    covered = 0.0
    for load, weight in entries:
        covered += weight
        if covered >= target:
            return load
    return entries[-1][0]


def fit_history(history: list[Block], name: str, options: Options) -> tuple[EffectiveModel | None, dict]:
    limit = options.recent_sessions if name == "adaptive" else options.cumulative_sessions
    sessions = list(dict.fromkeys(block.session for block in history))
    selected = set(sessions[-limit:] if limit else sessions)
    blocks = [block for block in history if block.session in selected]
    duration = sum(block.duration for block in blocks)
    record = {
        "training_sessions": ";".join(str(value) for value in sorted(selected)),
        "training_first_utc": blocks[0].points[0].utc.isoformat() if blocks else None,
        "training_last_utc": blocks[-1].points[-1].utc.isoformat() if blocks else None,
        "training_s": duration, "load_span": None, "fit_seconds": None, "status": "insufficient_time",
    }
    if duration < options.minimum_training_s:
        return None, record
    start = perf_counter()
    age = duration
    weights, loads = [], []
    sessions_to_fit = []
    for block in blocks:
        samples = [point.sample for point in block.points]
        sessions_to_fit.append(samples)
        block_weights = []
        for left, right in zip(samples, samples[1:]):
            dt = right.elapsed_s - left.elapsed_s
            age -= dt
            weight = dt
            if name == "adaptive":
                weight *= 2 ** (-max(0, age) / options.half_life_s)
            assert right.load is not None
            loads.append((right.load, weight))
            block_weights.append(weight)
        weights.append(block_weights)
    loads.sort()
    span = _quantile(loads, 0.95) - _quantile(loads, 0.05)
    record["load_span"] = span
    if span < options.minimum_load_span:
        record.update(status="insufficient_load_variation", fit_seconds=perf_counter() - start)
        return None, record
    try:
        model = fit(sessions_to_fit, weights=weights, bounds=options.bounds)
    except ValueError:
        record.update(status="ill_conditioned", fit_seconds=perf_counter() - start)
        return None, record
    record.update(status="fit", fit_seconds=perf_counter() - start)
    return model, record


def _edge(model: EffectiveModel, options: Options) -> bool:
    return model.rise_c <= 1e-9 or any(isclose(value, bound, abs_tol=1e-9) for value, bound in (
        (model.idle_c, options.idle_min_c), (model.idle_c + model.rise_c, options.full_load_max_c),
        (model.tau_s, options.tau_min_s), (model.tau_s, options.tau_max_s),
    ))


def predict_block(
    block: Block, model: EffectiveModel, aging: Aging, hot_c: float, mode: str,
) -> list[dict]:
    first = block.points[0].sample
    assert first.temperature_c is not None
    predicted = first.temperature_c
    persisted_load = first.load if first.load is not None else 0.0
    rows = []
    for left, right in zip(block.points, block.points[1:]):
        previous, measured = left.sample, right.sample
        assert previous.temperature_c is not None and measured.temperature_c is not None and measured.load is not None
        dt = measured.elapsed_s - previous.elapsed_s
        load = measured.load if mode == "observed_load" else persisted_load
        following = model.advance(predicted, load, dt)
        observed_damage = (aging.acceleration(previous.temperature_c) + aging.acceleration(measured.temperature_c)) * dt / 2
        predicted_damage = (aging.acceleration(predicted) + aging.acceleration(following)) * dt / 2
        rows.append({
            "timestamp_utc": right.utc.isoformat(), "elapsed_s": measured.elapsed_s, "duration_s": dt,
            "load_fraction": measured.load, "load_used": load, "observed_c": measured.temperature_c,
            "predicted_c": following, "initial_c": first.temperature_c,
            "regime": "hot" if measured.temperature_c >= hot_c else "cool",
            "observed_aging_s": observed_damage, "predicted_aging_s": predicted_damage,
            "aging_error_s": predicted_damage - observed_damage,
        })
        predicted = following
    return rows


def score(rows: list[dict]) -> dict:
    if not rows:
        return dict(samples=0, duration_s=0.0, mae_c=None, rmse_c=None, peak_error_c=None,
                    observed_aging_s=0.0, predicted_aging_s=0.0, aging_error_s=None,
                    abs_aging_error_s=None, interval_abs_aging_error_s=None, block_abs_aging_error_s=None)
    errors = [row["predicted_c"] - row["observed_c"] for row in rows]
    aging_error = sum(row["aging_error_s"] for row in rows)
    per_block = defaultdict(float)
    for row in rows:
        per_block[(row["session"], row["block"])] += row["aging_error_s"]
    return {
        "samples": len(rows), "duration_s": sum(row["duration_s"] for row in rows),
        "mae_c": sum(map(abs, errors)) / len(errors), "rmse_c": sqrt(sum(x*x for x in errors) / len(errors)),
        "peak_error_c": max(row["predicted_c"] for row in rows) - max(row["observed_c"] for row in rows),
        "observed_aging_s": sum(row["observed_aging_s"] for row in rows),
        "predicted_aging_s": sum(row["predicted_aging_s"] for row in rows),
        "aging_error_s": aging_error, "abs_aging_error_s": abs(aging_error),
        "interval_abs_aging_error_s": sum(abs(row["aging_error_s"]) for row in rows),
        "block_abs_aging_error_s": sum(map(abs, per_block.values())),
    }


def compare(sessions: list[Session], options: Options, aging: Aging) -> tuple[list[dict], list[dict], list[dict]]:
    history = [block for session in sessions[:2] for block in session.blocks]
    initial, fit_record = fit_history(history, "fixed", options)
    if initial is None:
        raise ValueError(f"initial calibration skipped: {fit_record['status']}")
    models = dict.fromkeys(MODELS, initial)
    preceding: dict[str, EffectiveModel] = {}
    updates, predictions, metrics = [], [], []
    for name in MODELS:
        updates.append({
            "session": 0, "block": 0, "model": name, "as_of_utc": sessions[1].end.isoformat(),
            "fit_completed_utc": datetime.now(timezone.utc).isoformat(), **fit_record,
            **asdict(initial), "at_bound": _edge(initial, options),
        })
    for session_index, session in enumerate(sessions[2:], 3):
        for block_index, block in enumerate(session.blocks, 1):
            for name in MODELS:
                for mode in LOAD_MODES:
                    tagged = {"session": session_index, "block": block_index, "model": name, "mode": mode}
                    rows = [
                        {**tagged, **row} for row in predict_block(block, models[name], aging, options.hot_c, mode)
                    ]
                    predictions.extend(rows)
                    measurements = score(rows)
                    previous_mae = previous_abs_aging = None
                    if name in preceding:
                        prior_rows = [
                            {**tagged, **row}
                            for row in predict_block(block, preceding[name], aging, options.hot_c, mode)
                        ]
                        prior = score(prior_rows)
                        previous_mae, previous_abs_aging = prior["mae_c"], prior["abs_aging_error_s"]
                    metrics.append({
                        **tagged, "start_s": block.points[0].sample.elapsed_s,
                        "end_s": block.points[-1].sample.elapsed_s, **measurements,
                        "previous_model_mae_c": previous_mae,
                        "mae_change_c": None if previous_mae is None else measurements["mae_c"] - previous_mae,
                        "previous_model_abs_aging_error_s": previous_abs_aging,
                        "abs_aging_error_change_s": None if previous_abs_aging is None else (
                            measurements["abs_aging_error_s"] - previous_abs_aging
                        ),
                    })
            history.append(block)
            preceding = {}
            for name in ("cumulative", "adaptive"):
                candidate, detail = fit_history(history, name, options)
                if candidate is not None:
                    preceding[name], models[name] = models[name], candidate
                updates.append({
                    "session": session_index, "block": block_index, "model": name,
                    "as_of_utc": block.points[-1].utc.isoformat(),
                    "fit_completed_utc": datetime.now(timezone.utc).isoformat(), **detail,
                    **asdict(models[name]), "at_bound": _edge(models[name], options),
                })
    if not predictions:
        raise ValueError("evaluation sessions contain no usable temperature and load intervals")
    return predictions, metrics, updates


def _write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run_adaptive(
    config: Path, training: list[Path], evaluation: list[Path], out: Path,
    phase: tuple[float, float] | None = None,
) -> None:
    if len(training) != 2 or not evaluation:
        raise ValueError("provide two seed sessions and at least one evaluation session")
    content = config.read_bytes()
    options, aging = load_options(content)
    sessions = [read_session(path, index, options) for index, path in enumerate([*training, *evaluation], 1)]
    if len(set(session.digest for session in sessions)) != len(sessions):
        raise ValueError("sessions must contain distinct recordings")
    if any(left.end > right.start for left, right in zip(sessions, sessions[1:])):
        raise ValueError("provide sessions in UTC order without overlapping recordings")
    if phase is not None and not (
        sessions[-1].blocks and 0 < phase[0] < phase[1]
        < sessions[-1].blocks[-1].points[-1].sample.elapsed_s
    ):
        raise ValueError("work start and end must fall within the last evaluation session")
    predictions, block_metrics, updates = compare(sessions, options, aging)
    grouped = defaultdict(list)
    for row in predictions:
        grouped[row["model"], row["mode"]].append(row)
    summary = []
    for (name, mode), rows in grouped.items():
        subsets = [(0, rows)]
        subsets.extend((index, [row for row in rows if row["session"] == index])
                       for index in range(3, len(sessions) + 1))
        for index, subset in subsets:
            for regime in ("all", "cool", "hot"):
                eligible = subset if regime == "all" else [row for row in subset if row["regime"] == regime]
                summary.append({"session": index, "model": name, "mode": mode, "regime": regime, **score(eligible)})
        if phase is not None:
            final = [row for row in rows if row["session"] == len(sessions)]
            start, end = phase
            for regime, lower, upper in (
                ("idle", 0, start), ("work_first_minute", start, min(start + 60, end)),
                ("work_later", min(start + 60, end), end),
                ("cooling_first_minute", end, end + 60), ("cooling_later", end + 60, float("inf")),
            ):
                eligible = [row for row in final if lower < row["elapsed_s"] <= upper]
                summary.append({
                    "session": len(sessions), "model": name, "mode": mode,
                    "regime": regime, **score(eligible),
                })
    new_output(out)
    (out / "adaptive_config.toml").write_bytes(content)
    _write_csv(out / "adaptive_predictions.csv", predictions)
    _write_csv(out / "adaptive_blocks.csv", block_metrics)
    _write_csv(out / "adaptive_updates.csv", updates)
    _write_csv(out / "adaptive_summary.csv", summary)
    _write_csv(out / "adaptive_sessions.csv", [
        {
            "session": index, "role": "seed" if index < 3 else "evaluation",
            "file": session.filename, "sha256": session.digest, "start_utc": session.start.isoformat(),
            "end_utc": session.end.isoformat(), **session.quality,
        }
        for index, session in enumerate(sessions, 1)
    ])
    (out / "adaptive_run.json").write_text(json.dumps({
        "evaluation_modes": {
            "observed_load": "temperature estimated from interval load observed during the block",
            "persisted_load": "forecast holds the last load known at block start, or zero if missing",
        },
        "relative_aging": "Arrhenius equivalent seconds calculated from temperature",
        "hot_intervals": "upper band selected by measured interval end temperature",
        "initial_temperature": "reset to the shared observed starting temperature at each block",
        "options": asdict(options), "aging": asdict(aging), "last_session_work_range_s": phase,
    }, indent=2) + "\n", encoding="utf-8")
