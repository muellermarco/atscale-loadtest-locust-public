"""Tests for query sets that span several catalogs and models.

Purpose
    Check that every pipeline step keeps each query on the catalog and model
    it was logged under, and that a set with one catalog and one model gives
    the same output as before.
Inputs
    The synthetic examples in examples/ and in-memory records. No AtScale
    instance: the export test runs against a local mock Container API.
Outputs
    None. Temporary files go to a temporary directory.
Run
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import argparse
import contextlib
import io
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "lib"))


def load(rel_path: str, name: str):
    """Import a pipeline script (hyphenated file name) as a module."""
    spec = importlib.util.spec_from_file_location(name, REPO / rel_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look the module up while it loads
    spec.loader.exec_module(module)
    return module


export = load("scripts/1-setup/export-queries.py", "export_queries")
convert = load("scripts/2-convert/convert-queries.py", "convert_queries")
gen = load("scripts/3-generate/generate-plans.py", "generate_plans")
postman = load("scripts/3-generate/generate-postman.py", "generate_postman")
report = load("scripts/5-report/build-report.py", "build_report")
diag = load("scripts/5-report/fetch-query-diagnostics.py", "fetch_query_diagnostics")
baseline = load("scripts/5-report/baseline-query-volume.py", "baseline_query_volume")
import _env  # noqa: E402
process = load("scripts/5-report/process-results.py", "process_results")

CAT_A, CAT_B = "cat-a-guid", "cat-b-guid"
CATALOGS_PAYLOAD = [
    {"id": CAT_A, "name": "Sales Insights - main", "models": [{"id": "m-a", "name": "internet_sales"}]},
    {"id": CAT_B, "name": "tpcds_main", "models": [{"id": "m-b", "name": "TPC-DS Benchmark Model"},
                                                     {"id": "m-b2", "name": "internet_sales"}]},
]
MDX_A = "SELECT {[Measures].[Sales Amount]} ON COLUMNS FROM [internet_sales]"
MDX_B = "SELECT {[Measures].[Store Sales]} ON COLUMNS FROM [TPC-DS Benchmark Model]"


def log_record(text: str, catalog_id: str, model_id: str, model_name: str, qid: str) -> dict:
    return {"queryId": qid, "inboundQueryText": text, "queryLanguage": "MDX", "catalogId": catalog_id,
            "modelId": model_id, "modelName": model_name, "receivedTime": "2026-12-01T10:00:00Z"}


def export_args(model: str | None, catalogs=True) -> argparse.Namespace:
    a = argparse.Namespace(model=model, model_label=None, catalog_id=None, model_id=None, min_count=1, top=0,
                           languages=("MDX", "DAX", "SQL"), start="2026-12-01T00:00:00.000Z", end="2026-12-02T00:00:00.000Z")
    a.targets = export.parse_targets(model)
    a.catalogs = export.Catalogs(CATALOGS_PAYLOAD) if catalogs else None
    return a


def converted_rows(records: list[dict], **kwargs) -> list[dict]:
    """Run _import_records into a temp dir; return the generator's view of the result."""
    tmp = Path(tempfile.mkdtemp())
    catalog_for = convert.plan_catalogs(records, env_schema=kwargs.get("env_schema", ""),
                                        catalog_retarget=convert.Retarget(kwargs.get("xmla_catalog"), "--xmla-catalog"),
                                        model_retarget=convert.Retarget(kwargs.get("model_override"), "--model-override"))
    convert._import_records(records, out_dir=tmp, source_client="test", source_file="t.json",
                            catalog_for=catalog_for, model_retarget=convert.Retarget(kwargs.get("model_override"), "--model-override"))
    return gen.load_converted(tmp)


def export_record(rid: str, sql: str, catalog: str | None, model: str, catalog_id: str = "c", language: str = "MDX") -> dict:
    rec = {"id": rid, "sql": sql, "language": language, "catalogId": catalog_id, "modelId": "m",
           "modelName": model, "weight": 1}
    if catalog:
        rec["catalogName"] = catalog
    return rec


class ExportTargets(unittest.TestCase):
    def test_parse_targets(self):
        self.assertEqual(export.parse_targets(" tpcds_main/TPC-DS Benchmark Model , internet_sales,internet_sales"),
                         [export.TargetFilter("tpcds_main", "TPC-DS Benchmark Model"), export.TargetFilter(None, "internet_sales")])
        self.assertEqual(export.parse_targets(None), [])
        with self.assertRaises(SystemExit):
            export.parse_targets("cat/")

    def test_resolve_by_id_and_by_logged_name(self):
        cats = export.Catalogs(CATALOGS_PAYLOAD)
        self.assertEqual(cats.resolve({"catalogId": CAT_B, "modelId": "m-b"}), ("tpcds_main", "TPC-DS Benchmark Model"))
        # Unknown model id, but the logged name is a model of that catalog (case ignored).
        self.assertEqual(cats.resolve({"catalogId": CAT_A, "modelId": "x", "modelName": "INTERNET_SALES"}),
                         ("Sales Insights - main", "internet_sales"))
        self.assertEqual(cats.resolve({"catalogId": "gone", "modelId": "x"}), (None, None))

    def test_unqualified_entry_matches_every_catalog(self):
        recs = [log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q1"),
                log_record(MDX_A, CAT_B, "m-b2", "internet_sales", "q2"),
                log_record(MDX_B, CAT_B, "m-b", "TPC-DS Benchmark Model", "q3")]
        groups, stats = export.group_statements(recs, export_args("internet_sales"))
        self.assertEqual(sorted(g["catalogName"] for g in groups), ["Sales Insights - main", "tpcds_main"])
        self.assertEqual(stats["other model or catalog"], 1)

    def test_resolved_name_beats_a_shared_label(self):
        # Both models are logged under the label "internet_sales"; only m-b2 is named so.
        payload = [{"id": CAT_B, "name": "tpcds_main", "models": [{"id": "m-b2", "name": "internet_sales"},
                                                                   {"id": "m-np", "name": "internet_sales_no_pii"}]}]
        a = export_args("tpcds_main/internet_sales")
        a.catalogs = export.Catalogs(payload)
        recs = [log_record(MDX_A, CAT_B, "m-b2", "internet_sales", "q1"),
                log_record(MDX_B, CAT_B, "m-np", "internet_sales", "q2")]
        groups, stats = export.group_statements(recs, a)
        self.assertEqual([g["modelName"] for g in groups], ["internet_sales"])
        self.assertEqual(stats["other model or catalog"], 1)

    def test_qualified_entry_limits_the_catalog(self):
        recs = [log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q1"),
                log_record(MDX_A, CAT_B, "m-b2", "internet_sales", "q2")]
        groups, _ = export.group_statements(recs, export_args("tpcds_main/internet_sales"))
        self.assertEqual([g["catalogName"] for g in groups], ["tpcds_main"])

    def test_same_statement_on_two_targets_gives_two_records_with_distinct_ids(self):
        recs = [log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q1"),
                log_record(MDX_A, CAT_B, "m-b2", "internet_sales", "q2"),
                log_record(MDX_A, CAT_B, "m-b2", "internet_sales", "q3")]
        a = export_args("internet_sales")
        groups, _ = export.group_statements(recs, a)
        records = export.to_records(groups, a, "test")
        self.assertEqual(len(records), 2)
        self.assertEqual(len({r["id"][:8] for r in records}), 2)
        self.assertEqual({(r["catalogName"], r["weight"]) for r in records}, {("Sales Insights - main", 1), ("tpcds_main", 2)})

    def test_unique_statement_keeps_its_plain_hash_id(self):
        a = export_args("internet_sales")
        groups, _ = export.group_statements([log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q1")], a)
        rec = export.to_records(groups, a, "test")[0]
        self.assertEqual(rec["id"], groups[0]["hash"][:8] + "-" + groups[0]["hash"][8:20])

    def test_unresolved_catalog_is_dropped_and_counted_when_names_are_needed(self):
        recs = [log_record(MDX_A, "deleted-guid", "m-x", "internet_sales", "q1"),
                log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q2")]
        groups, stats = export.group_statements(recs, export_args("internet_sales,TPC-DS Benchmark Model"))
        self.assertEqual(len(groups), 1)
        self.assertEqual(stats["unresolved catalog deleted-guid"], 1)

    def test_unresolved_catalog_is_kept_for_one_plain_model(self):
        # As before this change: a one-model export does not need catalog names.
        recs = [log_record(MDX_B, "deleted-guid", "m-x", "internet_sales", "q1")]
        groups, stats = export.group_statements(recs, export_args("internet_sales"))
        self.assertEqual(len(groups), 1)
        self.assertIsNone(groups[0]["catalogName"])
        self.assertEqual(stats["kept without catalog name"], 1)

    def test_targets_list_every_id_seen(self):
        records = [{"catalogName": "c", "modelName": "m", "catalogId": "c1", "modelId": "old", "weight": 1},
                   {"catalogName": "c", "modelName": "m", "catalogId": "c1", "modelId": "new", "weight": 2},
                   {"catalogName": "c", "modelName": "m", "catalogId": "c1", "modelId": "unknown", "weight": 1}]
        (t,) = export.summarize_targets(records)
        self.assertEqual((t["catalogIds"], t["modelIds"], t["executions"]), (["c1"], ["old", "new"], 4))

    def test_without_catalog_list_records_have_no_catalog_name(self):
        a = export_args("internet_sales", catalogs=False)
        groups, _ = export.group_statements([log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q1")], a)
        self.assertNotIn("catalogName", export.to_records(groups, a, "test")[0])

    def test_default_set_name(self):
        a = export_args("internet_sales,TPC-DS Benchmark Model")
        multi = [{"catalogName": "x", "modelName": "a", "weight": 1}, {"catalogName": "y", "modelName": "b", "weight": 1}]
        self.assertEqual(export.default_set_name(a, multi), "multi_20261202")
        a = export_args("Internet Sales")
        self.assertEqual(export.default_set_name(a, multi[:1]), "Internet_Sales_20261202")


class _MockApi(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path.endswith("/v1/catalogs"):
            body = CATALOGS_PAYLOAD
        elif path.endswith("/v1/query"):
            body = {"results": [log_record(MDX_A, CAT_A, "m-a", "internet_sales", "q1"),
                                log_record(MDX_B, CAT_B, "m-b", "TPC-DS Benchmark Model", "q2"),
                                log_record(MDX_B, "deleted-guid", "m-z", "TPC-DS Benchmark Model", "q3")],
                    "hasNextPage": False}
        else:
            self.send_response(404)
            self.end_headers()
            return
        out = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_args):
        pass


class ExportEndToEnd(unittest.TestCase):
    def test_export_against_mock_api(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _MockApi)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        out = Path(tempfile.mkdtemp()) / "export.json"
        # The export always writes its raw records to results/export-raw.json: put back what was there.
        raw = REPO / "results" / "export-raw.json"
        before = raw.read_bytes() if raw.exists() else None
        self.addCleanup(lambda: raw.write_bytes(before) if before is not None else raw.unlink(missing_ok=True))
        env = {"PATH": os.environ["PATH"], "ATSCALE_API_BASE": f"http://127.0.0.1:{server.server_port}/api",
               "ATSCALE_API_TOKEN": "test", "ATSCALE_TABLE": "Sales Insights - main/internet_sales,TPC-DS Benchmark Model"}
        proc = subprocess.run([sys.executable, str(REPO / "scripts/1-setup/export-queries.py"), "--start",
                               "2026-12-01T00:00:00Z", "--end", "2026-12-02T00:00:00Z", "--out", str(out)],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        records = json.loads(out.read_text())
        self.assertEqual({(r["catalogName"], r["modelName"]) for r in records},
                         {("Sales Insights - main", "internet_sales"), ("tpcds_main", "TPC-DS Benchmark Model")})
        self.assertIn("deleted-guid (1)", proc.stderr)


class ConvertCatalogs(unittest.TestCase):
    def test_single_catalog_keeps_atscale_schema(self):
        rows = converted_rows([export_record("aaaaaaaa", MDX_A, "Sales Insights - main", "internet_sales")], env_schema="dev_branch")
        self.assertIn("<Catalog>dev_branch</Catalog>", rows[0]["body"])

    def test_single_catalog_without_env_uses_catalog_name(self):
        rows = converted_rows([export_record("aaaaaaaa", MDX_A, "Sales Insights - main", "internet_sales")])
        self.assertIn("<Catalog>Sales Insights - main</Catalog>", rows[0]["body"])

    def test_multi_catalog_uses_each_records_catalog(self):
        rows = converted_rows([export_record("aaaaaaaa", MDX_A, "Sales Insights - main", "internet_sales", "c1"),
                               export_record("bbbbbbbb", "EVALUATE 'x'", "tpcds_main", "TPC-DS Benchmark Model", "c2", "DAX")],
                              env_schema="ignored")
        by_id = {r["source_id"]: r for r in rows}
        self.assertIn("<Catalog>Sales Insights - main</Catalog>", by_id["aaaaaaaa"]["body"])
        self.assertIn("<Catalog>tpcds_main</Catalog>", by_id["bbbbbbbb"]["body"])
        self.assertIn("<Cube>TPC-DS Benchmark Model</Cube>", by_id["bbbbbbbb"]["body"])

    def test_multi_catalog_without_names_stops(self):
        with self.assertRaises(SystemExit):
            converted_rows([export_record("aaaaaaaa", MDX_A, None, "internet_sales", "c1"),
                            export_record("bbbbbbbb", MDX_B, None, "TPC-DS Benchmark Model", "c2")])

    def test_plain_override_on_multi_catalog_set_stops(self):
        with self.assertRaises(SystemExit):
            converted_rows([export_record("aaaaaaaa", MDX_A, "a", "internet_sales", "c1"),
                            export_record("bbbbbbbb", MDX_B, "b", "TPC-DS Benchmark Model", "c2")], xmla_catalog=["dev"])
        with self.assertRaises(SystemExit):
            converted_rows([export_record("aaaaaaaa", MDX_A, "a", "internet_sales", "c1"),
                            export_record("bbbbbbbb", MDX_B, "b", "TPC-DS Benchmark Model", "c2")], model_override=["x"])

    def test_mappings_retarget_one_target_only(self):
        rows = converted_rows([export_record("aaaaaaaa", MDX_A, "a", "internet_sales", "c1"),
                               export_record("bbbbbbbb", MDX_B, "b", "TPC-DS Benchmark Model", "c2")],
                              xmla_catalog=["b=b_dev"], model_override=["internet_sales=internet_sales_dev"])
        by_id = {r["source_id"]: r for r in rows}
        self.assertIn("<Catalog>a</Catalog>", by_id["aaaaaaaa"]["body"])
        self.assertIn("FROM [internet_sales_dev]", by_id["aaaaaaaa"]["body"])
        self.assertIn("<Catalog>b_dev</Catalog>", by_id["bbbbbbbb"]["body"])
        self.assertIn("FROM [TPC-DS Benchmark Model]", by_id["bbbbbbbb"]["body"])

    def test_stale_atscale_schema_warns(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rows = converted_rows([export_record("aaaaaaaa", MDX_A, "tpcds_main", "internet_sales")], env_schema="Sales Insights - SF")
        self.assertIn("<Catalog>Sales Insights - SF</Catalog>", rows[0]["body"])
        self.assertIn("differs from the catalog the queries were logged on ('tpcds_main')", err.getvalue())

    def test_retarget_rejects_mixed_forms(self):
        with self.assertRaises(SystemExit):
            convert.Retarget(["x", "a=b"], "--xmla-catalog")


class GenerateMultiTarget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        records = json.loads((REPO / "examples/multi-target/1-extracted/example-queries.json").read_text())
        cls.queries = converted_rows(records)
        cls.targets = gen.targets_of(cls.queries)

    def render(self, queries, **kw):
        return gen.build_plan(queries, query_set="s", stage_id="t", users=1, ramp_up_sec=1.0, think=(0.0, 0.0), cycles=1,
                              defaults={"catalog": kw.get("catalog", ""), "model": kw.get("model", ""), "label": "L"})

    def test_targets_are_sorted_pairs(self):
        self.assertEqual(self.targets, [("Sales Insights - main", "internet_sales"), ("tpcds_benchmark_main", "TPC-DS Benchmark Model")])

    def test_plan_uses_numbered_variables_per_target(self):
        plan = self.render(self.queries)
        raw = json.dumps(plan["queries"])
        self.assertTrue(plan["multi_target"])
        self.assertNotIn("${CatalogName}", raw)
        self.assertEqual(plan["targets"][1], {"n": 2, "catalog": "tpcds_benchmark_main", "model": "TPC-DS Benchmark Model"})
        self.assertIn("FROM [${ModelName_2}]", raw)
        self.assertIn("<Cube>${ModelName_1}</Cube>", raw)
        self.assertEqual({q["target"] for q in plan["queries"]}, {1, 2})

    def test_single_target_plan_keeps_plain_variables(self):
        one = [q for q in self.queries if q["model"] == "internet_sales"]
        plan = self.render(one, catalog="C", model="M")
        self.assertFalse(plan["multi_target"])
        self.assertEqual(plan["targets"], [{"n": 1, "catalog": "C", "model": "M"}])
        self.assertNotIn("CatalogName_1", json.dumps(plan))

    def test_cache_flags_reach_every_query(self):
        plan = self.render(self.queries)
        xmla = [q for q in plan["queries"] if q["language"] != "SQL"]
        self.assertEqual(sum(q["body"].count("<UseQueryCache>${QueryCacheFlag}</UseQueryCache>") for q in xmla), len(xmla))

    def test_postman_gets_per_target_variables(self):
        col = postman.build(self.render(self.queries), None, None, "https://x")
        keys = {v["key"]: v["value"] for v in col["variable"]}
        self.assertEqual(keys["CatalogName_1"], "Sales Insights - main")
        self.assertEqual(keys["ModelName_2"], "TPC-DS Benchmark Model")
        self.assertEqual(keys["QueryCacheFlag"], "true")
        self.assertNotIn("CatalogName", keys)
        bodies = json.dumps([i["request"]["body"]["raw"] for folder in col["item"] for i in folder["item"]])
        self.assertIn("{{CatalogName_2}}", bodies)
        self.assertNotIn("${", bodies)


class EnvHelpers(unittest.TestCase):
    def test_single_model(self):
        self.assertEqual(_env.single_model("Internet Sales"), "Internet Sales")
        self.assertEqual(_env.single_model(" cat - x/internet_sales "), "internet_sales")
        self.assertEqual(_env.single_model("a,b"), "")
        self.assertEqual(_env.single_model(""), "")


class SingleTargetUnchanged(unittest.TestCase):
    """The committed one-target example plan must still come out byte for byte."""

    def test_plan_matches_committed_example(self):
        records = json.loads((REPO / "examples/1-extracted/example-queries.json").read_text())
        queries = converted_rows(records, xmla_catalog=["SET_CATALOG_NAME"])
        plan = gen.build_plan(queries, query_set="example", stage_id="loadtest-10u", users=10, ramp_up_sec=10.0,
                              think=(0.75, 0.75), cycles=1,
                              defaults={"catalog": "SET_CATALOG_NAME", "model": "SET_MODEL_NAME", "label": "InteractiveRun"})
        committed = json.loads((REPO / "examples/3-ready/locust/loadtest-10u-allqueries.json").read_text())
        # The converted file names carry the conversion time: compare without them.
        for q in plan["queries"] + committed["queries"]:
            q.pop("filename")
        self.assertEqual(plan, committed)


class ReportPerTarget(unittest.TestCase):
    def sample(self, label, success=True, elapsed=100.0, ts=1000.0, qid=""):
        return {"label": label, "target": report.label_target(label), "success": success, "elapsed": elapsed,
                "timestamp_ms": ts, "query_id": qid}

    def test_label_target(self):
        self.assertEqual(report.label_target("Q01 MDX ab - Label: L - Catalog: Sales Insights - SF - Model: Internet Sales - Threads: 10 - Loops: 1"),
                         ("Sales Insights - SF", "Internet Sales"))
        self.assertEqual(report.label_target("XMLA Execute - Catalog: a - Model: b - c"), ("a", "b - c"))
        self.assertIsNone(report.label_target("XMLA Execute"))

    def test_rows_only_for_two_or_more_targets(self):
        one = [self.sample("XMLA Execute - Catalog: a - Model: m")]
        self.assertEqual(report.build_target_rows(one, []), [])
        samples = one + [self.sample("XMLA Execute - Catalog: b - Model: n", success=False, ts=3000.0, qid="q9")]
        rows = report.build_target_rows(samples, [{"queryId": "q9", "optimization": ["CACHE"]}])
        self.assertEqual([(r["catalog"], r["samples"], r["errors"]) for r in rows], [("a", 1, 0), ("b", 1, 1)])
        self.assertEqual(rows[1]["cache_hit_rate"], 1.0)

    def test_diagnostics_sees_targets_in_samples(self):
        samples_csv = Path(tempfile.mkdtemp()) / "results.csv"
        samples_csv.write_text('timeStamp,label,success\n1,"XMLA Execute - Catalog: a - Model: m",true\n'
                       '2,"Q01 MDX x - Label: L - Catalog: b - Model: n - Threads: 1 - Loops: 1",true\n')
        self.assertEqual(diag.targets_in_samples(samples_csv), {("a", "m"), ("b", "n")})

    def test_baseline_matches_by_id_or_model_name(self):
        targets = [{"catalog": "c", "model": "M", "catalogIds": ["c1"], "modelIds": ["m-old"]}]
        self.assertEqual(baseline.target_index({"catalogId": "c1", "modelId": "m-old"}, targets), 0)
        self.assertEqual(baseline.target_index({"catalogId": "c1", "modelId": "m-new", "modelName": "m"}, targets), 0)
        self.assertIsNone(baseline.target_index({"catalogId": "c2", "modelId": "m-old"}, targets))

    def test_run_info_lists_targets(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "summary.json").write_text(json.dumps({"meta": {"targets": [{"catalog": "a", "model": "m", "samples": 1}]}}))
        self.assertEqual(process.run_targets(tmp)["targets"][0]["catalog"], "a")


if __name__ == "__main__":
    unittest.main()
