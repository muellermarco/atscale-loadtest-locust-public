"""Tests for the value report and the value suite.

Purpose
    Check run selection, the savings and stability numbers, the yearly
    projection, the "not measured" handling, HTML escaping, and the order
    and labels of `loadtest suite value`.
Inputs
    Synthetic run folders from tests/value_fixture.py in a temporary folder.
    No AtScale instance, no Locust.
Run
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "lib"))
sys.path.insert(0, str(REPO / "tests"))

import lt_run  # noqa: E402
import lt_value  # noqa: E402
import value_fixture as fx  # noqa: E402
import value_runs as vr  # noqa: E402


def _load(rel_path: str, name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO / rel_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


vrep = _load("scripts/5-report/build-value-report.py", "build_value_report")


def settings(**over) -> "vrep.Settings":
    base = dict(queries_per_day=None, queries_per_day_source="", working_days=250.0, eur_per_hour=None,
                current_p95_ms=None, current_label="Current solution today", max_ratio=1.5, max_error_pct=1.0)
    return vrep.Settings(**{**base, **over})


class ValueReportCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def summary(self, slots=None, explicit=(), **over):
        fx.write_suite(self.root, slots)
        chosen, skipped = vr.select(vr.find_runs(self.root, fx.SET), [vr.read_meta(Path(p)) for p in explicit])
        return vrep.build_summary(chosen, skipped, settings(**over), fx.SET)


class FullSuite(ValueReportCase):
    def test_savings_and_stability(self):
        s = self.summary()
        self.assertEqual(s["missing"], [])
        self.assertEqual(s["headline_users"], 1)
        wait = s["savings"]["1"]["wait"]
        self.assertEqual(wait["matched"], len(fx.QUERIES))
        self.assertGreater(wait["speedup"], 5)
        self.assertGreater(s["savings"]["1"]["warehouse"]["total_saved"], 0)
        self.assertTrue(s["stability"]["passed"])
        self.assertEqual((s["stability"]["base_users"], s["stability"]["top_users"]), (1, 50))
        self.assertGreater(s["stability"]["noaggs_ratio"], s["stability"]["ratio"])

    def test_extrapolation_formula(self):
        s = self.summary(queries_per_day=1000.0, eur_per_hour=10.0)
        ext = s["extrapolation"]
        mean = s["savings"]["1"]["wait"]["mean_saved"]
        self.assertAlmostEqual(ext["wait_hours_per_year"], 1000 * 250 * mean / 3_600_000)
        self.assertAlmostEqual(ext["warehouse_eur_per_year"], ext["warehouse_hours_per_year"] * 10)

    def test_no_projection_without_volume(self):
        self.assertIsNone(self.summary()["extrapolation"])

    def test_first_touch_and_curve(self):
        s = self.summary()
        self.assertLess(s["first_touch"]["cold"]["agg_rate"], s["first_touch"]["warm"]["agg_rate"])
        self.assertEqual(s["agg_curve"]["run"], vr.WARMUP_PREFIX)
        self.assertTrue(s["agg_curve"]["slices"])

    def test_stability_fails_on_ratio(self):
        self.assertFalse(self.summary(max_error_pct=1.0, max_ratio=1.01)["stability"]["passed"])


class Selection(ValueReportCase):
    def test_latest_run_wins_and_explicit_wins_over_latest(self):
        fx.write_suite(self.root, [("nocache", 1)])
        newer = fx.write_run(self.root, "nocache", 1, hour=20)
        older = fx.write_run(self.root, "nocache", 1, hour=5)
        chosen, _ = vr.select(vr.find_runs(self.root, fx.SET), [])
        self.assertEqual(chosen[("nocache", 1)].path, newer)
        chosen, _ = vr.select(vr.find_runs(self.root, fx.SET), [vr.read_meta(older)])
        self.assertEqual(chosen[("nocache", 1)].path, older)

    def test_warmup_is_its_own_slot(self):
        fx.write_suite(self.root, [("warmup", 1), ("nocache", 1)])
        chosen, _ = vr.select(vr.find_runs(self.root, fx.SET), [])
        self.assertEqual(set(chosen), {(vr.WARMUP_PREFIX, 1), ("nocache", 1)})

    def test_burst_runs_are_left_out(self):
        folder = fx.write_run(self.root, "nocache", 100, hour=9)
        info = json.loads((folder / "run-info.json").read_text())
        info["stage_id"] = "loadtest-100u-burst"
        (folder / "run-info.json").write_text(json.dumps(info))
        chosen, skipped = vr.select(vr.find_runs(self.root, fx.SET), [])
        self.assertEqual(chosen, {})
        self.assertEqual(len(skipped), 1)

    def test_other_sets_are_ignored(self):
        fx.write_suite(self.root, [("nocache", 1)])
        self.assertEqual(vr.find_runs(self.root, "another_set"), [])


class MissingRuns(ValueReportCase):
    def test_partial_suite_says_not_measured(self):
        s = self.summary([("nocache", 1), ("nocache", 10)])
        self.assertIsNone(s["headline_users"])
        self.assertEqual(s["savings"], {})
        self.assertIsNotNone(s["stability"])
        commands = {m["command"] for m in s["missing"]}
        self.assertIn("loadtest run 10u --mode noaggs", commands)
        self.assertIn("loadtest run 1u --mode nocache --label warmup-nocache", commands)
        page = vrep.render_page(s)
        self.assertIn("User wait time saved: not measured", page)

    def test_no_nocache_run_is_an_error(self):
        with self.assertRaises(SystemExit):
            self.summary([("noaggs", 1)])


class Numbers(unittest.TestCase):
    def test_negative_savings_stay_in(self):
        c = vr.compare({"a": 1000.0, "b": 100.0}, {"a": 200.0, "b": 300.0})
        self.assertEqual(c["slower_with_atscale"], 1)
        self.assertAlmostEqual(c["total_saved"], 600.0)
        self.assertAlmostEqual(c["mean_saved"], 300.0)

    def test_no_common_queries(self):
        self.assertIsNone(vr.compare({"a": 1.0}, {"b": 1.0}))

    def test_parse_duration(self):
        self.assertEqual(vrep.parse_duration_ms("12s"), 12000)
        self.assertEqual(vrep.parse_duration_ms("800ms"), 800)
        self.assertEqual(vrep.parse_duration_ms("2.5"), 2500)
        with self.assertRaises(ValueError):
            vrep.parse_duration_ms("fast")

    def test_settings_reject_bad_numbers(self):
        args = argparse.Namespace(queries_per_day="-5", working_days=None, eur_per_hour=None, current_p95=None,
                                  current_label=None, max_ratio=None, max_error_pct=None, baseline=Path("/nonexistent"))
        with self.assertRaises(ValueError):
            vrep.load_settings(args)

    def test_query_label_parsing(self):
        label = "Q03 MDX 1a2b3c03 - Label: Sales by region - Catalog: C - Model: M - Threads: 10 - Loops: 1"
        self.assertEqual(vr.query_id(label), "1a2b3c03")
        self.assertEqual(vr.query_text(label), "MDX 1a2b3c03 (Sales by region)")


class Rendering(ValueReportCase):
    def test_labels_are_escaped(self):
        fx.write_suite(self.root, [("noaggs", 1), ("nocache", 1)])
        for csv_path in self.root.glob("*/results.csv"):
            text = csv_path.read_text().replace("Label: Dashboard 1 ", "Label: <script>x</script> ")
            csv_path.write_text(text)
        chosen, skipped = vr.select(vr.find_runs(self.root, fx.SET), [])
        page = vrep.render_page(vrep.build_summary(chosen, skipped, settings(current_label="<b>SSAS</b>",
                                                                               current_p95_ms=9000.0), fx.SET))
        self.assertNotIn("<script>x", page)
        self.assertNotIn("<b>SSAS", page)
        self.assertIn("&lt;script&gt;", page)

    def test_main_writes_both_files(self):
        fx.write_suite(self.root)
        out = self.root / "out"
        with mock.patch.dict("os.environ", {"VALUE_QUERIES_PER_DAY": "500"}, clear=False):
            code = vrep.main(["--set", fx.SET, "--archive-dir", str(self.root), "--out", str(out)])
        self.assertEqual(code, 0)
        summary = json.loads((out / "value-summary.json").read_text())
        self.assertEqual(summary["extrapolation"]["queries_per_day"], 500.0)
        self.assertIn("<svg", (out / "value-report.html").read_text())


class Suite(unittest.TestCase):
    def test_steps_order_and_labels(self):
        steps = lt_value.suite_steps(with_cache=False)
        self.assertEqual([(s.stage, s.mode) for s in steps],
                         [("1u", "nocache"), ("1u", "noaggs"), ("10u", "noaggs"),
                          ("1u", "nocache"), ("10u", "nocache"), ("50u", "nocache")])
        self.assertEqual(steps[0].label, "warmup-nocache")
        self.assertEqual(lt_value.suite_steps(with_cache=True)[-1], lt_value.Step("50u", "cache"))

    def test_run_command_passes_label(self):
        with mock.patch.object(lt_run.lt_venv, "ensure", return_value=Path("/py")):
            cmd = lt_run._run_command(Path("/plan.json"), {"mode": "nocache", "label": "warmup-nocache"})
        self.assertEqual(cmd[-2:], ["--label", "warmup-nocache"])

    def test_warmup_label_marks_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = vr.read_meta(fx.write_run(Path(tmp), "warmup", 1, hour=8))
        self.assertTrue(meta.warmup)
        self.assertEqual(meta.mode, "nocache")


if __name__ == "__main__":
    unittest.main()
