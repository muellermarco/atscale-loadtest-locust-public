"""End-to-end tests of a Locust run against local mock XMLA and SQL endpoints.

Purpose
    Run scripts/4-run/run-test.py with real Locust on a small query set and
    check what the AtScale side would see and what the report pipeline
    gets: every user sends every query once, the catalog, model and cache
    flags reach the requests, SQL runs on its own connections, failures and
    query ids land in results.csv, and the run is reported and archived.
Inputs
    tests/mock_atscale.py servers on 127.0.0.1. The scripts run in a copy of
    the repository in a temporary folder, so nothing in this repository
    (config/.env, results/, results-archive/) is read or changed.
    Needs .venv with Locust (loadtest setup); the tests skip without it.
Run
    python3 -m unittest tests.test_locust_run -v
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
import mock_atscale  # noqa: E402

VENV_PYTHON = REPO / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
RUN_TIMEOUT_SEC = 180
MDX = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <Execute xmlns="urn:schemas-microsoft-com:xml-analysis">
      <Command><Statement>SELECT {{[Measures].[{measure}]}} ON COLUMNS FROM [internet_sales]</Statement></Command>
      <Properties><PropertyList>
        <Catalog>Logged Catalog</Catalog>
        <Format>Multidimensional</Format>
      </PropertyList></Properties>
    </Execute>
  </soap:Body>
</soap:Envelope>
"""
SQL = 'SELECT "Sales Amount" FROM "Logged Catalog"."internet_sales"'


def locust_available() -> bool:
    if not VENV_PYTHON.is_file():
        return False
    return subprocess.run([str(VENV_PYTHON), "-c", "import locust"], capture_output=True, timeout=60).returncode == 0


def write_query(folder: Path, stem: str, language: str, body: str) -> None:
    suffix = ".sql" if language == "SQL" else ".xml"
    (folder / f"{stem}{suffix}").write_text(body, encoding="utf-8")
    meta = {"model": "internet_sales", "source_model": "internet_sales", "language": language,
            "xmla_catalog": "Logged Catalog", "source_id": f"{stem[-8:]}-0000", "weight": 1}
    (folder / f"{stem}.meta.json").write_text(json.dumps(meta), encoding="utf-8")


@unittest.skipUnless(locust_available(), "needs .venv with Locust: run loadtest setup")
class LocustRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="locust-e2e-"))
        cls.root = cls.tmp / "repo"
        shutil.copytree(REPO / "scripts", cls.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        converted = cls.root / "queries" / "2-converted" / "s1"
        converted.mkdir(parents=True)
        write_query(converted, "20261201T000000Z_aaaaaaa1", "MDX", MDX.format(measure="Sales Amount"))
        write_query(converted, "20261201T000000Z_aaaaaaa2", "MDX", MDX.format(measure="MOCK_FAULT"))
        write_query(converted, "20261201T000000Z_aaaaaaa3", "SQL", SQL)
        stages = cls.root / "stages.csv"
        stages.write_text(
            "stage,order,users_min,users_max,ramp_up_sec,hold_sec,think_min_sec,think_max_sec,target_qpm_min,target_qpm_max,plan_file,purpose\n"
            "loadtest-1u,0,1,1,1,0,0,0,0,0,loadtest-1u-allqueries.json,1 user\n"
            "loadtest-6u,1,6,6,3,0,0.05,0.05,0,0,loadtest-6u-allqueries.json,6 users\n", encoding="utf-8")
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith(("ATSCALE_", "SQL_", "XMLA_", "LOADTEST_", "QUERY_SET"))}
        cls.env.update({"ATSCALE_SCHEMA": "Run Catalog & Co", "ATSCALE_TABLE": "Run Model"})
        subprocess.run([sys.executable, str(cls.root / "scripts/3-generate/generate-plans.py"), "--set", "s1", "--all-stages",
                        "--stages-csv", str(stages)], cwd=cls.root, env=cls.env, check=True, capture_output=True, timeout=60)
        cls.plans = cls.root / "queries" / "3-ready" / "locust" / "s1"
        shutil.copy(stages, cls.plans / "stages.csv")  # as loadtest prepare does

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_stage(self, plan: str, *extra: str) -> tuple[subprocess.CompletedProcess, list[dict], mock_atscale.XmlaServer, mock_atscale.SqlServer]:
        with mock_atscale.XmlaServer() as xmla, mock_atscale.SqlServer() as sql:
            env = {**self.env, "XMLA_ENDPOINT": xmla.url, "SQL_ENDPOINT": sql.url, "SQL_USER": "u", "SQL_PAT": "secret-pat"}
            proc = subprocess.run([str(VENV_PYTHON), str(self.root / "scripts/4-run/run-test.py"), str(self.plans / plan),
                                   "--skip-diagnostics", *extra], cwd=self.root, env=env, capture_output=True, text=True,
                                  timeout=RUN_TIMEOUT_SEC)
        results = self.root / "results" / "results.csv"
        rows = []
        if results.is_file():
            with results.open(newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        return proc, rows, xmla, sql

    def test_every_user_sends_every_query_once(self):
        original = mock_atscale.DELAY_SEC
        mock_atscale.DELAY_SEC = 0.6  # slower than the 0.5 s start interval, so users overlap
        try:
            proc, rows, xmla, sql = self.run_stage("loadtest-6u-allqueries.json")
        finally:
            mock_atscale.DELAY_SEC = original
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        self.assertEqual(len(rows), 18)
        by_query = {}
        for r in rows:
            by_query.setdefault(r["label"].split(" - ")[0], []).append(r)
        self.assertEqual({k: len(v) for k, v in by_query.items()}, {"Q01 MDX aaaaaaa1": 6, "Q02 MDX aaaaaaa2": 6, "Q03 SQL aaaaaaa3": 6})
        self.assertTrue(all(r["success"] == "true" and len(r["atscale_query_id"]) == 36 for r in by_query["Q01 MDX aaaaaaa1"]))
        self.assertTrue(all(r["success"] == "false" and r["responseMessage"] == "Mock fault for the test" for r in by_query["Q02 MDX aaaaaaa2"]))
        self.assertTrue(all(r["success"] == "true" and r["responseMessage"] == "3 rows" for r in by_query["Q03 SQL aaaaaaa3"]))
        self.assertTrue(all(" - Catalog: Run Catalog & Co - Model: Run Model - Threads: 6" in r["label"] for r in rows))
        self.assertTrue(rows[0]["threadName"].startswith("loadtest-6u - 6 users x 3 queries"))
        # Ramp-up 3 s for 6 users: user i starts at i * 0.5 s, and no user starts twice.
        first = {}
        for r in rows:
            first[r["threadName"]] = min(first.get(r["threadName"], 1e18), int(r["timeStamp"]))
        self.assertEqual(len(first), 6)
        spread = (max(first.values()) - min(first.values())) / 1000
        self.assertTrue(2.0 <= spread <= 3.5, f"start spread {spread:.2f}s")
        # What AtScale saw: the catalog and model from config/.env (XML-escaped), the cache flags of mode cache.
        self.assertEqual(len(xmla.recorder.bodies), 12)
        self.assertTrue(all("<Catalog>Run Catalog &amp; Co</Catalog>" in b and "FROM [Run Model]" in b
                            and "<UseQueryCache>true</UseQueryCache>" in b for b in xmla.recorder.bodies))
        self.assertGreater(xmla.recorder.max_in_flight, 1, "the users did not run concurrently")
        queries = [s for s in sql.recorder.sql if not s.startswith("set ")]
        self.assertEqual(queries, ['SELECT "Sales Amount" FROM "Run Catalog & Co"."Run Model"'] * 6)
        self.assertEqual(sorted(s for s in sql.recorder.sql if s.startswith("set "))[:2],
                         ["set create_aggregates = true", "set create_aggregates = true"])
        # Reported and archived; the SQL password and the XMLA token stay out of the run files.
        archived = list((self.root / "results-archive").glob("*_s1_loadtest-6u-allqueries_cache"))
        self.assertEqual(len(archived), 1)
        info = json.loads((archived[0] / "run-info.json").read_text())
        self.assertEqual(info["headline"]["samples"], 18)
        self.assertEqual(info["headline"]["errors"], 6)
        self.assertTrue(info["executor"].startswith("Locust "))
        self.assertTrue((archived[0] / "summary-report.html").is_file())
        self.assertTrue((archived[0] / "locust-report.html").is_file())
        for f in archived[0].rglob("*"):
            if f.is_file() and f.suffix in (".json", ".csv", ".md", ".html"):
                text = f.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn("mocktoken123", text, f.name)
                self.assertNotIn("secret-pat", text, f.name)

    def test_noaggs_mode_reaches_xmla_and_sql(self):
        proc, rows, xmla, sql = self.run_stage("loadtest-1u-allqueries.json", "--mode", "noaggs", "--var", "ModelName=Other")
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        self.assertEqual(len(rows), 3)
        self.assertTrue(all("<UseQueryCache>false</UseQueryCache>" in b and "<UseAggregates>false</UseAggregates>" in b
                            and "FROM [Other]" in b for b in xmla.recorder.bodies))
        self.assertIn("set use_local_cache = false", sql.recorder.sql)
        self.assertIn("set create_aggregates = false", sql.recorder.sql)

    @unittest.skipIf(os.name == "nt", "--processes needs fork()")
    def test_two_processes(self):
        proc, rows, _xmla, _sql = self.run_stage("loadtest-6u-allqueries.json", "--processes", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        self.assertEqual(len(rows), 18)
        self.assertEqual(len({r["threadName"].rsplit(" ", 1)[1].split("-")[0] for r in rows}), 2)

    def test_duration_repeats_the_sequence(self):
        proc, rows, _xmla, _sql = self.run_stage("loadtest-1u-allqueries.json", "--duration", "4s")
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        self.assertGreater(len(rows), 9, "one user should repeat the 3 queries many times in 4 s")
        span = (max(int(r["timeStamp"]) for r in rows) - min(int(r["timeStamp"]) for r in rows)) / 1000
        self.assertLess(span, 6)

    def test_timeout_fails_the_query_not_the_run(self):
        original = mock_atscale.DELAY_SEC
        mock_atscale.DELAY_SEC = 2.5
        try:
            proc, rows, _xmla, _sql = self.run_stage("loadtest-1u-allqueries.json", "--timeout", "1")
        finally:
            mock_atscale.DELAY_SEC = original
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["success"] == "false" for r in rows))
        self.assertTrue(all(float(r["elapsed"]) < 2000 for r in rows))


if __name__ == "__main__":
    unittest.main()
