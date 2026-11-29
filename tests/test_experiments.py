import math
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from cpu_cooling.calibrate import fit, metrics, validation_rows
from cpu_cooling.collect import cpu_usage, discover, package_power
from cpu_cooling.control import Policy, apply_limit
from cpu_cooling.models import Response, integrated_aging
from cpu_cooling.settings import load_settings
from cpu_cooling.simulate import Workload, chemistry, comparison_policies, match_energy, run_policy
from cpu_cooling.traces import Sample, contiguous_segments, read_samples, replay_loads

CONFIG = Path(__file__).resolve().parents[1] / "configs/default.toml"


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.settings = load_settings(CONFIG.read_bytes())

    def test_arrhenius_reference_and_hot_temperature(self):
        aging = self.settings.aging
        self.assertEqual(aging.acceleration(60), 1)
        self.assertAlmostEqual(aging.acceleration(70), 2.04, delta=0.01)
        self.assertEqual(integrated_aging(aging, Response(60, 30), 60, 600, 1), 600)

    def test_equal_mean_changes_aging_but_equal_histograms_agree(self):
        summaries, intervals = chemistry(self.settings)
        by_activation = {}
        for row in summaries:
            self.assertEqual(row["mean_c"], 60)
            self.assertEqual(row["duration_s"], 3600)
            by_activation.setdefault(row["activation_ev"], {})[row["history"]] = row["aging_equivalent_s"]
        for results in by_activation.values():
            self.assertEqual(results["constant"], 3600)
            self.assertGreater(results["single_change"], results["constant"])
            self.assertAlmostEqual(results["single_change"], results["repeated_changes"])
        self.assertAlmostEqual(by_activation[0.7]["single_change"] / 60, 75, delta=1)
        self.assertTrue(all(row["end_s"] > row["start_s"] for row in intervals))

    def test_energy_and_thermal_equilibrium(self):
        thermal = self.settings.thermal
        self.assertEqual(thermal.fan_wh(1, 3600), 3)
        self.assertAlmostEqual(thermal.fan_wh(0.5, 3600), 3 / 8)
        response = thermal.response(0.9, 0.6, 25)
        self.assertAlmostEqual(response.equilibrium_c, 72.6)
        self.assertAlmostEqual(response.temperature(40, 3600), 72.6)
        self.assertAlmostEqual(Response(70, 30).time_above(50, 30, 60), 30 * (1 - math.log(2)))

    def test_policy_grid_and_boundary_rules(self):
        policies = comparison_policies(self.settings)
        self.assertEqual([policy.speed for policy in policies if policy.name == "fixed"], [0.3, 0.45, 0.6, 0.8, 1])
        self.assertEqual([policy.horizon_s for policy in policies if policy.name == "predictive"], [10, 30, 60, 120])
        self.assertEqual(Policy("temperature").request(self.settings, 60, 0.1), 0.6)
        self.assertEqual(Policy("predictive", horizon_s=30, weight=0).request(self.settings, 40, 0.1), 0.3)
        self.assertEqual(apply_limit(self.settings, 74.98, 0.9, 0.3), 0.6)

    def test_predictive_tie_prefers_low_speed(self):
        settings = replace(self.settings, thermal=replace(self.settings.thermal, fan_w_k=0))
        policy = Policy("predictive", horizon_s=10, weight=1)
        self.assertEqual(policy.request(settings, 40, 0.1), 0.3)

    def test_impossible_limit_is_reported(self):
        sim = replace(self.settings.simulation, ambient_c=90)
        settings = replace(self.settings, simulation=sim)
        row, trace = run_policy(settings, Workload("impossible", "synthetic", [1] * 180),
                                Policy("fixed", speed=0.3), "test", "base", keep_trace=True)
        self.assertFalse(row["limit_ok"])
        self.assertGreater(row["above_limit_s"], 0)
        self.assertEqual(trace[-1]["applied_rpm_ratio"], 1)

    def test_integration_refinement_keeps_fixed_control_schedule(self):
        workload = Workload("constant", "synthetic", [0.9] * 60)
        policy = Policy("fixed", speed=0.6)
        refined = replace(self.settings, simulation=replace(self.settings.simulation, integration_s=0.5))
        normal, _ = run_policy(self.settings, workload, policy, "normal", "base")
        fine, _ = run_policy(refined, workload, policy, "fine", "base")
        self.assertEqual(normal["peak_c"], fine["peak_c"])
        self.assertEqual(normal["fan_wh"], fine["fan_wh"])
        self.assertAlmostEqual(normal["aging_equivalent_s"], fine["aging_equivalent_s"], delta=0.02)

    def test_same_energy_and_unmatchable_results(self):
        workload = Workload("low", "synthetic", [0.1] * 60)
        dynamic, _ = run_policy(self.settings, workload, Policy("temperature"), "dynamic", "base")
        match = match_energy(self.settings, workload, dynamic)
        self.assertEqual(match["status"], "matched")
        self.assertAlmostEqual(match["aging_difference_s"], 0)
        self.assertEqual(match_energy(self.settings, workload, {**dynamic, "limit_ok": False})["status"],
                         "dynamic_above_limit")
        high = Workload("high", "synthetic", [0.9] * 900)
        high_dynamic = {**dynamic, "fan_wh": self.settings.thermal.fan_wh(0.3, 900)}
        self.assertEqual(match_energy(self.settings, high, high_dynamic)["status"], "energy_difference")


class TelemetryTests(unittest.TestCase):
    def test_cpu_and_energy_counter_deltas(self):
        self.assertIsNone(cpu_usage(None, (8, 0, 0, 2, 0, 0, 0, 0)))
        self.assertEqual(cpu_usage((0,) * 8, (8, 0, 0, 1, 1, 0, 0, 0)), 80)
        self.assertIsNone(cpu_usage((8,) * 8, (0,) * 8))
        self.assertEqual(package_power(900_000, 100_000, 1_000_000, 0.5), 0.4)
        self.assertIsNone(package_power(500_000, 1_000, 1_000_000, 1))
        self.assertIsNone(package_power(900_000, 100_000, None, 1))

    def test_sensor_selection_and_missing_package_counter(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            cpu = base / "hwmon/hwmon0"
            cpu.mkdir(parents=True)
            for channel, value in {"name": "k10temp", "temp1_label": "Tctl", "temp1_input": "49000",
                                   "temp2_label": "Tdie", "temp2_input": "47000"}.items():
                (cpu / channel).write_text(value)
            package = base / "powercap/intel-rapl:0"
            package.mkdir(parents=True)
            (package / "name").write_text("package-0")
            sensors = discover(cpu.parent, package.parent)
            self.assertEqual(sensors.temperature.name, "k10temp:Tdie")
            self.assertEqual(sensors.temperature.value(1000), 47)
            self.assertTrue(sensors.package_found)
            self.assertIsNone(sensors.energy)
            self.assertIsNone(sensors.fan)

    def test_gaps_and_interval_weighted_replay(self):
        samples = [Sample(0, None, None), Sample(0.5, 0.1, None), Sample(1, 0.9, None),
                   Sample(8, 0.2, None), Sample(9, 0.3, None)]
        self.assertEqual(len(contiguous_segments(samples, 1)), 2)
        start, loads = replay_loads(samples, 1, 1)
        self.assertEqual(start, 0)
        self.assertEqual(loads, [0.5])
        with self.assertRaises(ValueError):
            replay_loads(samples, 1, 2)

    def test_csv_rejects_nonmonotone_times(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "series.csv"
            path.write_text("elapsed_s,cpu_percent,cpu_temp_c\n0,,40\n1,50,41\n1,20,42\n")
            with self.assertRaisesRegex(ValueError, "series.csv:4"):
                read_samples(path, require_temperature=True)

    def test_fit_and_independent_holdout(self):
        def session(initial, shift):
            temperature = initial
            samples = [Sample(0, None, temperature)]
            for index in range(1, 101):
                load = 0.75 if (index + shift) % 40 < 20 else 0.15
                temperature = Response(36 + 25 * load, 20).temperature(temperature, 1)
                samples.append(Sample(index, load, temperature))
            return samples

        fitted = fit([session(38, 0), session(40, 10)])
        rows = validation_rows(fitted, [session(45, 18)])
        self.assertFalse(rows[0]["used_in_error"])
        self.assertAlmostEqual(fitted.tau_s, 20, delta=1)
        self.assertLess(metrics(rows, "predicted_c")["mae_c"], 0.2)
        self.assertGreater(metrics(rows, "baseline_c")["mae_c"], 1)


if __name__ == "__main__":
    unittest.main()
