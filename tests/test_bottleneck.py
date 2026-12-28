"""Tests for the bottleneck analysis of the AtScale dashboard (scripts/5-report/build-report.py).

Purpose
    Check that a diagnostics record is split into its parts (Outbound into queue
    wait and execution), that the verdict names the right cause, that the
    duration histogram counts correctly, and that the HTML escapes query ids.

Run
    python3 -m unittest tests.test_bottleneck
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "lib"))


def _load_report():
    spec = importlib.util.spec_from_file_location("build_report_bottleneck", REPO / "scripts/5-report/build-report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


report = _load_report()


def diag(qid: str, *, inbound=10.0, planning=10.0, outbound=100.0, wait=0.0, result=1.0,
         cache=False, aggs=True, total=None, status="successful", dialect="DatabricksSQL-1.0") -> dict:
    return {
        "queryId": qid, "status": status, "startTime": "2026-12-18T13:53:51.048752Z",
        "duration": total if total is not None else inbound + planning + outbound + result,
        "warehouse_wait_ms": wait,
        "optimization": (["CACHE"] if cache else []) + (["AGGS"] if aggs else []),
        "events": [{"name": "Inbound Query", "duration": inbound}, {"name": "Planning", "duration": planning},
                   {"name": "Outbound", "duration": outbound}, {"name": "Result Processing", "duration": result}],
        "subquery_count": 1, "dialect": dialect,
    }


def verdict_of(records: list[dict], client: dict | None = None) -> tuple[str, list[str], dict]:
    queries = [report.decompose(d, (client or {}).get(d["queryId"])) for d in records]
    summary = report.bottleneck_summary(queries)
    title, _text, checks = report.verdict(summary)
    return title, checks, summary


class DecomposeTest(unittest.TestCase):
    def test_outbound_splits_into_wait_and_execution(self):
        q = report.decompose(diag("a", outbound=800.0, wait=796.0), client_ms=900.0)
        self.assertEqual(q["parts"]["wait"], 796.0)
        self.assertAlmostEqual(q["parts"]["exec"], 4.0)
        self.assertAlmostEqual(sum(q["parts"].values()), q["total"])
        self.assertEqual(q["dominant"], "wait")
        self.assertAlmostEqual(q["outside"], 900.0 - q["total"])

    def test_wait_longer_than_outbound_is_capped(self):
        q = report.decompose(diag("a", outbound=100.0, wait=500.0))
        self.assertEqual(q["parts"]["wait"], 100.0)
        self.assertEqual(q["parts"]["exec"], 0.0)

    def test_no_events_and_no_client_time(self):
        self.assertIsNone(report.decompose({"queryId": "x", "events": []}))
        self.assertIsNone(report.decompose(diag("a"))["outside"])

    def test_client_faster_than_atscale_gives_zero_outside(self):
        self.assertEqual(report.decompose(diag("a"), client_ms=1.0)["outside"], 0.0)


class VerdictTest(unittest.TestCase):
    def test_wait_before_cache_hits_is_a_queue_inside_atscale(self):
        title, _, summary = verdict_of([diag(f"q{i}", outbound=1000.0, wait=990.0, cache=True) for i in range(3)])
        self.assertEqual(title, "Queue inside AtScale")
        self.assertEqual(summary["top_side"], "engine")
        self.assertGreaterEqual(summary["top_share"], report.MAIN_BOTTLENECK_SHARE)

    def test_warehouse_queue_points_to_vertical_sizing_on_databricks(self):
        title, checks, summary = verdict_of([diag(f"q{i}", outbound=1000.0, wait=900.0) for i in range(3)])
        self.assertEqual(title, "Data warehouse: Databricks")
        self.assertEqual(summary["top_side"], "warehouse")
        self.assertIn("vertical scaling", checks[0])
        self.assertIn("SQL warehouse", checks[0])
        self.assertNotIn(report.EXEC_CHECK, checks)

    def test_queue_and_execution_add_up_on_the_warehouse(self):
        """The run that motivated this: queue 35 %, execution 38 %, planning 13 %, outside 10 % of the time."""
        record = diag("q", inbound=4.0, planning=130.0, outbound=730.0, wait=350.0, result=6.0)
        title, checks, summary = verdict_of([record], client={"q": record["duration"] + 100.0})
        self.assertEqual(title, "Data warehouse: Databricks")
        self.assertGreaterEqual(summary["top_share"], report.MAIN_BOTTLENECK_SHARE)
        self.assertAlmostEqual(summary["top_share"], 730.0 / 970.0)
        self.assertEqual(checks[0], report.EXEC_CHECK)  # execution is the larger warehouse part
        self.assertTrue(any("vertical scaling" in c for c in checks))

    def test_long_execution_on_the_warehouse(self):
        title, checks, _ = verdict_of([diag("q", outbound=5000.0, wait=10.0, aggs=False)])
        self.assertEqual(title, "Data warehouse: Databricks")
        self.assertEqual(checks, [report.EXEC_CHECK])

    def test_platform_from_the_dialect(self):
        _, checks, _ = verdict_of([diag("q", outbound=1000.0, wait=900.0, dialect="Snowflake-1.0")])
        self.assertIn("Snowflake warehouse", checks[0])
        title, checks, _ = verdict_of([diag("q", outbound=1000.0, wait=900.0, dialect="Postgres")])
        self.assertEqual(title, "Data warehouse: the data warehouse")

    def test_long_planning_points_at_the_engine(self):
        title, _, _ = verdict_of([diag("q", planning=3000.0, outbound=200.0)])
        self.assertEqual(title, "AtScale engine: planning")

    def test_outside_atscale(self):
        record = diag("q", outbound=100.0)
        title, _, summary = verdict_of([record], client={"q": record["duration"] + 5000.0})
        self.assertEqual(title, report.OUTSIDE_LABEL)
        self.assertEqual(summary["top_side"], "outside")

    def test_no_main_bottleneck_below_half(self):
        record = diag("q", inbound=200.0, planning=200.0, outbound=400.0, wait=0.0, result=0.0)
        queries = [report.decompose(record, record["duration"] + 400.0)]
        summary = report.bottleneck_summary(queries)
        self.assertLess(summary["top_share"], report.MAIN_BOTTLENECK_SHARE)
        self.assertIn("no single bottleneck", report._verdict_html(summary, 1, 0))


class HistogramTest(unittest.TestCase):
    def test_counts_and_trimming(self):
        queries = [report.decompose(diag(f"q{i}", outbound=ms, wait=0.0, inbound=0.0, planning=0.0, result=0.0, total=ms))
                   for i, ms in enumerate([150.0, 200.0, 3000.0, 70000.0])]
        bins = report.histogram_bins(queries)
        self.assertEqual(bins[0]["label"], "100 ms–250 ms")
        self.assertEqual(bins[-1]["label"], "≥ 60 s")
        self.assertEqual(sum(sum(b["by_part"].values()) for b in bins), 4)
        self.assertEqual(sum(bins[0]["by_part"].values()), 2)
        self.assertEqual(bins[0]["by_part"]["exec"], 2)

    def test_empty(self):
        self.assertEqual(report.histogram_bins([]), [])


class SectionsTest(unittest.TestCase):
    def test_empty_diagnostics_render_nothing(self):
        self.assertEqual(report.bottleneck_sections([], None), "")

    def test_sections_escape_query_ids_and_join_client_time(self):
        records = [diag("<script>x</script>", outbound=900.0, wait=880.0, cache=True), diag("b", outbound=300.0)]
        samples = [{"query_id": "b", "elapsed": 600.0}]
        page = report.bottleneck_sections(records, samples)
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;", page)
        for text in ("Where the bottleneck is", "Query durations", "slowest queries", report.OUTSIDE_LABEL):
            self.assertIn(text, page)

    def test_dashboard_still_renders_without_samples(self):
        page = report.render_dashboard_html([], {"model": "m"}, [diag("a")])
        self.assertIn("Where the bottleneck is", page)


if __name__ == "__main__":
    unittest.main()
