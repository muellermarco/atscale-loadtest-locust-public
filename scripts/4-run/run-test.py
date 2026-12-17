#!/usr/bin/env python3
"""Run one Locust stage plan, then diagnose, report and archive the run.

Purpose
    Start Locust with scripts/4-run/locustfile.py for one plan of
    queries/3-ready/locust/<set>/, record the run window, merge the sample
    files into results/results.csv, and hand over to
    scripts/5-report/process-results.py (AtScale diagnostics, reports,
    archive in results-archive/). One command per run, on every OS.

Inputs
    plan                 the plan .json, e.g. queries/3-ready/locust/<set>/loadtest-10u-allqueries.json
    --mode               cache (default), nocache (no query or aggregate cache),
                         noaggs (nocache and no aggregates: every query goes to the warehouse)
    --timeout SEC        seconds before a query fails with a timeout (default 300)
    --ui                 open the Locust web UI on http://127.0.0.1:8089 instead of a headless run
    --processes N        use N Locust processes (CPU cores); not on Windows
    --duration TIME      repeat the query sequence until TIME ends (e.g. 30m, 2h): a soak test
    --var NAME=VALUE     override a plan variable, e.g. --var CatalogName_2=my_catalog_dev
    --label TEXT         suffix of the archive folder (default: the mode)
    --insecure           no TLS certificate checks (self-signed demo instances only)
    --skip-diagnostics   do not call the AtScale query API after the run
    config/.env          XMLA_ENDPOINT; SQL_ENDPOINT, SQL_USER, SQL_PAT for SQL queries;
                         optional CA_BUNDLE, HTTPS_PROXY, LOCUST_ARGS (extra Locust options)

Outputs
    results/results.csv, results/locust-report.html, results/run-window.json,
    then everything process-results.py writes.

Run
    loadtest run <stage> calls it with the Python of .venv. By hand:
    .venv/bin/python scripts/4-run/run-test.py queries/3-ready/locust/<set>/loadtest-1u-allqueries.json
"""
from __future__ import annotations

import argparse
import csv
import heapq
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import _env  # noqa: E402

REPO_ROOT = _env.REPO_ROOT
RESULTS_DIR = REPO_ROOT / "results"
PARTS_DIR = RESULTS_DIR / "parts"
RESULTS_CSV = RESULTS_DIR / "results.csv"
LOCUST_REPORT = RESULTS_DIR / "locust-report.html"
LOCUSTFILE = Path(__file__).resolve().parent / "locustfile.py"
PROCESS_RESULTS = REPO_ROOT / "scripts" / "5-report" / "process-results.py"
MODES = {
    "cache": {"QueryCacheFlag": "true", "UseAggregatesFlag": "true", "GenerateAggregatesFlag": "true"},
    "nocache": {"QueryCacheFlag": "false", "UseAggregatesFlag": "true", "GenerateAggregatesFlag": "true"},
    "noaggs": {"QueryCacheFlag": "false", "UseAggregatesFlag": "false", "GenerateAggregatesFlag": "false"},
}
UI_LINGER_SEC = 600
# Files of the previous run that must not leak into this run's report.
STALE = ("results.csv", "locust-report.html", "run-window.json", "query-diagnostics.jsonl")
_VAR = re.compile(r"^(CatalogName|ModelName)(_\d+)?=|^Label=")
_DURATION = re.compile(r"^\d+(h|m|s)(\d+(m|s))?(\d+s)?$")


def log(msg: str) -> None:
    print(f"[run-test] {msg}", flush=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_vars(items: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        if not _VAR.match(item):
            raise SystemExit(f"--var {item!r}: use CatalogName=.., ModelName=.., CatalogName_N=.., ModelName_N=.. or Label=..")
        name, value = item.split("=", 1)
        out[name] = value
    return out


def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Cannot read the plan {path}: {exc}") from exc
    if plan.get("format") != "atscale-locust-plan/1":
        raise SystemExit(f"{path} is not a plan of scripts/3-generate/generate-plans.py")
    return plan


def default_vars(plan: dict) -> dict[str, str]:
    """A one-target plan runs on ATSCALE_SCHEMA and the model of ATSCALE_TABLE from config/.env,
    like the JMeter run scripts did. Multi-target plans keep their own names unless --var says otherwise."""
    if plan.get("multi_target"):
        return {}
    out = {}
    if os.environ.get("ATSCALE_SCHEMA"):
        out["CatalogName"] = os.environ["ATSCALE_SCHEMA"]
    model = _env.single_model(os.environ.get("ATSCALE_TABLE", ""))
    if model:
        out["ModelName"] = model
    return out


def check_endpoints(plan: dict) -> None:
    languages = {q["language"] for q in plan["queries"]}
    if languages - {"SQL"} and not os.environ.get("XMLA_ENDPOINT"):
        raise SystemExit("Set XMLA_ENDPOINT in config/.env (the plan has MDX or DAX queries).")
    if "SQL" in languages:
        missing = [k for k in ("SQL_ENDPOINT", "SQL_USER", "SQL_PAT") if not os.environ.get(k)]
        if missing:
            raise SystemExit(f"Set {', '.join(missing)} in config/.env (the plan has SQL queries).")
    if os.environ.get("CA_BUNDLE") and not Path(os.environ["CA_BUNDLE"]).is_file():
        raise SystemExit(f"CA_BUNDLE={os.environ['CA_BUNDLE']} is not a file.")


def clean_results() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    for name in STALE:
        (RESULTS_DIR / name).unlink(missing_ok=True)
    shutil.rmtree(PARTS_DIR, ignore_errors=True)


def locust_command(plan: dict, args: argparse.Namespace) -> list[str]:
    users = int(plan["users"])
    # All users start at once; the locustfile staggers their first query over
    # the plan's ramp-up (see its docstring for why not Locust's spawn rate).
    cmd = [sys.executable, "-m", "locust", "-f", str(LOCUSTFILE), "-u", str(users), "-r", str(users),
           "--html", str(LOCUST_REPORT), "--exit-code-on-error", "0", "--only-summary", "--stop-timeout", "0"]
    if args.ui:
        cmd += ["--autostart", "--web-host", "127.0.0.1"]
    else:
        cmd.append("--headless")
    if args.duration:
        cmd += ["-t", args.duration]
    if args.processes > 1:
        cmd += ["--processes", str(args.processes)]
    cmd += shlex.split(os.environ.get("LOCUST_ARGS", ""))
    return cmd


def run_locust(cmd: list[str], child_env: dict[str, str]) -> int:
    """Run Locust; Ctrl+C stops the load, and the samples so far still get a report."""
    log(" ".join(shlex.quote(c) for c in cmd))
    proc = subprocess.Popen(cmd, cwd=REPO_ROOT, env=child_env)
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            log("Stopping: Locust finishes the queries in flight, then the report is built from the samples so far.")


def merge_samples() -> int:
    """results/parts/samples-*.csv -> results/results.csv. Returns the row count.

    Each process writes a sample when its query ends, so every part is in end
    time order; the merge keeps that order across processes, the order of a
    JMeter results file."""
    parts = sorted(PARTS_DIR.glob("samples-*.csv"))
    readers, files = [], []
    try:
        for part in parts:
            f = part.open(newline="", encoding="utf-8")
            files.append(f)
            readers.append(csv.DictReader(f))
        fields = readers[0].fieldnames if readers else None
        rows = 0
        with RESULTS_CSV.open("w", newline="", encoding="utf-8") as out:
            writer = None
            for row in heapq.merge(*readers, key=lambda r: int(r.get("timeStamp") or 0) + int(r.get("elapsed") or 0)):
                if writer is None:
                    writer = csv.DictWriter(out, fieldnames=fields)
                    writer.writeheader()
                writer.writerow(row)
                rows += 1
            if writer is None and fields:
                csv.DictWriter(out, fieldnames=fields).writeheader()
    finally:
        for f in files:
            f.close()
    shutil.rmtree(PARTS_DIR, ignore_errors=True)
    return rows


def locust_version() -> str:
    try:
        import locust
        return locust.__version__
    except ImportError:
        return "unknown"


def write_run_window(start: str, end: str, plan_path: Path, plan: dict, args: argparse.Namespace) -> None:
    info = {
        "start": start, "end": end,
        # The XMLA URL carries the access token: store it masked; the reports copy it.
        "xmla_endpoint": re.sub(r"/xmla/[^/?#]+", "/xmla/<token>", os.environ.get("XMLA_ENDPOINT", "")),
        "plan": _rel(plan_path),
        "executor": f"Locust {locust_version()}",
        "processes": args.processes,
        "mode": args.mode,
    }
    if args.duration:
        info["duration"] = args.duration
    if any(q["language"] == "SQL" for q in plan["queries"]):
        # Without the query string: it can hold a password.
        info["sql_endpoint"] = os.environ.get("SQL_ENDPOINT", "").split("?")[0]
    (RESULTS_DIR / "run-window.json").write_text(json.dumps(info, indent=2), encoding="utf-8")


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--mode", choices=sorted(MODES), default="cache")
    parser.add_argument("--timeout", type=int, default=None, metavar="SEC")
    parser.add_argument("--ui", action="store_true")
    parser.add_argument("--processes", type=int, default=1)
    parser.add_argument("--duration", default=None, metavar="TIME")
    parser.add_argument("--var", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--label", default=None)
    parser.add_argument("--insecure", action="store_true")
    parser.add_argument("--skip-diagnostics", action="store_true")
    args = parser.parse_args()

    _env.load_env()
    plan_path = args.plan if args.plan.is_absolute() else (Path.cwd() / args.plan)
    if not plan_path.is_file():
        plan_path = REPO_ROOT / args.plan
    plan = load_plan(plan_path)
    check_endpoints(plan)
    if args.processes < 1:
        raise SystemExit("--processes must be 1 or more")
    if args.processes > 1 and os.name == "nt":
        raise SystemExit("--processes needs fork(), which Windows does not have. Run without it (one process handles 100 users).")
    if args.duration and not _DURATION.match(args.duration):
        raise SystemExit(f"--duration {args.duration!r}: use a time like 30m, 2h or 1h30m")
    if args.timeout is not None and args.timeout < 1:
        raise SystemExit("--timeout must be 1 second or more")

    child_env = {
        **os.environ,
        "LOADTEST_PLAN": str(plan_path),
        "LOADTEST_PARTS_DIR": str(PARTS_DIR),
        "LOADTEST_FLAGS": json.dumps(MODES[args.mode]),
        "LOADTEST_VARS": json.dumps({**default_vars(plan), **parse_vars(args.var)}),
        "LOADTEST_INSECURE": "1" if args.insecure else "0",
        "LOADTEST_UI": "1" if args.ui else "0",
        "LOADTEST_PROCESSES": str(args.processes),
    }
    if args.timeout:
        child_env["LOADTEST_TIMEOUT_SEC"] = str(args.timeout)
    if args.duration:
        child_env["LOADTEST_CYCLES"] = "0"
    if args.ui:
        child_env.setdefault("LOADTEST_UI_LINGER_SEC", str(UI_LINGER_SEC))
        log(f"Web UI: http://127.0.0.1:8089 . The test starts at once. The UI closes "
            f"{float(child_env['LOADTEST_UI_LINGER_SEC']):g} s after the last user finished (Ctrl+C closes it sooner); "
            "then the report is built.")

    clean_results()
    start = utc_now()
    code = run_locust(locust_command(plan, args), child_env)
    end = utc_now()
    rows = merge_samples()
    write_run_window(start, end, plan_path, plan, args)
    log(f"Run window: {start} -> {end}; {rows} samples -> {_rel(RESULTS_CSV)}")
    if code != 0:
        log(f"Locust ended with exit code {code}.")
    if rows == 0:
        log("No query was sent, so there is nothing to report. Check the Locust output above.")
        return 1

    cmd = [sys.executable, str(PROCESS_RESULTS), "--plan", _rel(plan_path), "--label", args.label or args.mode]
    if args.insecure:
        cmd.append("--insecure")
    if args.skip_diagnostics:
        cmd.append("--skip-diagnostics")
    return subprocess.call(cmd, cwd=REPO_ROOT)


if __name__ == "__main__":
    sys.exit(main())
