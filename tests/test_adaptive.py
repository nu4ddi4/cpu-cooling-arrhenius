import csv
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from cpu_cooling.adaptive import (
    Block, Point, Session, compare, fit_history, load_options, predict_block, read_session, score,
)
from cpu_cooling.calibrate import EffectiveModel
from cpu_cooling.control import Policy
from cpu_cooling.settings import load_settings
from cpu_cooling.simulate import Workload, match_aging, run_policy
from cpu_cooling.traces import Sample

CONFIGS = Path(__file__).resolve().parents[1] / "configs"
EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        options, self.aging = load_options((CONFIGS / "adaptive.toml").read_bytes())
        self.options = replace(options, block_s=30, minimum_training_s=60, half_life_s=30)

    def session(self, index, count, idle):
        actual = EffectiveModel(idle, 24, 15)
        start = EPOCH + timedelta(hours=index)
        samples = [Point(Sample(0, None, idle), start)]
        temperature = idle
        for step in range(1, count * 30 + 1):
            usage = 0.6 if step % 12 < 6 else 0.1
            temperature = actual.advance(temperature, usage, 1)
            samples.append(Point(Sample(step, usage, temperature), start + timedelta(seconds=step)))
        blocks = [Block(index, samples[offset:offset + 31]) for offset in range(0, count * 30, 30)]
        return Session(f"session-{index}", str(index), start, samples[-1].utc, blocks, {})

    def test_adapts_to_shift_and_preserves_fixed_coefficients(self):
        sessions = [self.session(1, 2, 35), self.session(2, 2, 35), self.session(3, 5, 46)]
        _, metrics, updates = compare(sessions, self.options, self.aging)
        first = [row["mae_c"] for row in metrics if row["block"] == 1 and row["mode"] == "observed_load"]
        self.assertEqual(len(set(first)), 1)
        final = {row["model"]: row for row in metrics if row["block"] == 5 and row["mode"] == "observed_load"}
        self.assertLess(final["adaptive"]["mae_c"], final["fixed"]["mae_c"])
        self.assertLess(final["adaptive"]["abs_aging_error_s"], final["fixed"]["abs_aging_error_s"])
        self.assertEqual(sum(row["model"] == "fixed" for row in updates), 1)
        self.assertTrue(all(row["idle_c"] + row["rise_c"] <= 110 + 1e-8 for row in updates))
        self.assertTrue(all(row["training_last_utc"] <= row["as_of_utc"] for row in updates))

    def test_later_data_cannot_rewrite_an_earlier_block(self):
        seed = [self.session(1, 2, 35), self.session(2, 2, 35)]
        evaluation = self.session(3, 2, 46)
        old, _, _ = compare([*seed, evaluation], self.options, self.aging)
        latest = evaluation.blocks[-1]
        changed = replace(latest, points=[latest.points[0], *[
            replace(point, sample=replace(point.sample, temperature_c=65)) for point in latest.points[1:]
        ]])
        new, _, _ = compare([*seed, replace(evaluation, blocks=[evaluation.blocks[0], changed])],
                            self.options, self.aging)
        self.assertEqual([row for row in old if row["block"] == 1], [row for row in new if row["block"] == 1])

    def test_recent_fit_can_be_worse_when_the_old_regime_returns(self):
        sessions = [self.session(1, 2, 35), self.session(2, 2, 35),
                    self.session(3, 5, 46), self.session(4, 1, 35)]
        _, metrics, _ = compare(sessions, self.options, self.aging)
        returned = {row["model"]: row["mae_c"] for row in metrics
                    if row["session"] == 4 and row["mode"] == "observed_load"}
        self.assertGreater(returned["adaptive"], returned["fixed"])

    def test_insufficient_load_variation_skips_refit(self):
        block = self.session(1, 1, 40).blocks[0]
        flat = replace(block, points=[replace(point, sample=replace(point.sample, load=0.1))
                                     for point in block.points])
        candidate, details = fit_history([flat], "adaptive", replace(self.options, minimum_training_s=10))
        self.assertIsNone(candidate)
        self.assertEqual(details["status"], "insufficient_load_variation")

    def test_actual_forecast_uses_only_load_known_at_start(self):
        block = self.session(3, 1, 40).blocks[0]
        changed = replace(block, points=[block.points[0], *[
            replace(point, sample=replace(point.sample, load=0.9)) for point in block.points[1:]
        ]])
        model = EffectiveModel(40, 20, 15)
        def temperatures(used_block, mode):
            return [row["predicted_c"] for row in predict_block(used_block, model, self.aging, 60, mode)]
        self.assertEqual(temperatures(block, "persisted_load"), temperatures(changed, "persisted_load"))
        self.assertNotEqual(temperatures(block, "observed_load"), temperatures(changed, "observed_load"))

    def test_gap_and_sensor_error_do_not_bridge_time(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.csv"
            readings = [(0, "", 60), (1, 30, 61), (2, 30, 900), (3, 50, 69),
                        (4, 70, 68), (13, 20, 60), (14, 20, 59)]
            with path.open("w", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(("timestamp_utc", "elapsed_s", "cpu_percent", "cpu_temp_c"))
                for t, load, temperature in readings:
                    writer.writerow(((EPOCH + timedelta(seconds=t)).isoformat(), t, load, temperature))
            session = read_session(path, 1, self.options)
        self.assertEqual(session.quality["invalid_temperature"], 1)
        self.assertEqual(session.quality["gaps"], 1)
        self.assertEqual([block.duration for block in session.blocks], [1, 1, 1])
        self.assertEqual(session.blocks[1].points[0].sample.temperature_c, 69)

    def test_hot_errors_can_dominate_and_signed_errors_can_cancel(self):
        rows = [
            {"session": 1, "block": 1, "predicted_c": 52, "observed_c": 50,
             "duration_s": 1, "aging_error_s": 1, "observed_aging_s": 1, "predicted_aging_s": 2},
            {"session": 1, "block": 2, "predicted_c": 68, "observed_c": 70,
             "duration_s": 1, "aging_error_s": -1, "observed_aging_s": 2, "predicted_aging_s": 1},
        ]
        result = score(rows)
        self.assertEqual(result["aging_error_s"], 0)
        self.assertEqual(result["block_abs_aging_error_s"], 2)
        self.assertEqual(result["mae_c"], 2)
        self.assertIsNone(score([])["mae_c"])


class EqualAgingTests(unittest.TestCase):
    def test_fixed_speed_recovers_a_feasible_same_aging_target(self):
        settings = load_settings((CONFIGS / "default.toml").read_bytes())
        workload = Workload("test", "synthetic", [0.5] * 60)
        reference, _ = run_policy(settings, workload, Policy("fixed", speed=0.7), "fixed", "base")
        result = match_aging(settings, workload, reference)
        self.assertEqual(result["status"], "matched")
        self.assertAlmostEqual(result["fixed_rpm_ratio"], 0.7, places=5)
        self.assertAlmostEqual(result["fan_wh_difference"], 0, places=6)
        outside = {**reference, "aging_equivalent_s": reference["aging_equivalent_s"] / 100}
        self.assertNotEqual(match_aging(settings, workload, outside)["status"], "matched")


if __name__ == "__main__":
    unittest.main()
