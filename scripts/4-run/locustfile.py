"""Locust virtual users for one stage plan: XMLA (MDX, DAX) and SQL queries against AtScale.

Purpose
    Each virtual user sends every query of the plan once, in the plan's
    order, with a pause before each query (the pacing of AtScale's TPC-DS
    benchmark plan), then stops. When the last user stops, the run ends.

    Ramp-up works like a JMeter thread group: Locust starts all users at
    once, and user i (0-based, across all processes) waits
    i * ramp_up_sec / users before its first query. Locust's own spawn rate
    is not used for the ramp-up: Locust tops the user count up to the
    target on every spawn step, so users that finished early would start
    again.
    With cycles 0 in the plan (run-test.py --duration), users repeat the
    sequence until Locust's run time ends.

    XMLA queries are SOAP Execute POSTs on XMLA_ENDPOINT (FastHttpUser,
    geventhttpclient). SQL queries run on SQL_ENDPOINT over the PostgreSQL
    wire protocol (scripts/lib/pgwire.py), one connection per user. A
    sample fails on a non-200 status, a SOAP fault, a SQL error, a network
    error or the query timeout. A failed query does not stop its user.

Inputs (environment, set by scripts/4-run/run-test.py)
    LOADTEST_PLAN          the plan .json (scripts/3-generate/generate-plans.py)
    LOADTEST_PARTS_DIR     folder for the per-process sample files
    LOADTEST_TIMEOUT_SEC   seconds before a query fails with a timeout (default 300)
    LOADTEST_FLAGS         JSON: QueryCacheFlag, UseAggregatesFlag, GenerateAggregatesFlag
    LOADTEST_VARS          JSON: CatalogName, ModelName, CatalogName_N, ... overrides
    LOADTEST_CYCLES        overrides the plan's cycles (0 = until the run time ends)
    LOADTEST_PROCESSES     number of Locust worker processes (default 1), for the start delays
    LOADTEST_INSECURE      1 = no TLS certificate checks (self-signed demo instances only)
    LOADTEST_UI            1 = web UI run: stop the test at the end, keep the UI open
    LOADTEST_UI_LINGER_SEC seconds the web UI stays open after the test (default 600)
    XMLA_ENDPOINT, SQL_ENDPOINT, SQL_USER, SQL_PAT, CA_BUNDLE, HTTPS_PROXY

Output
    <LOADTEST_PARTS_DIR>/samples-<pid>.csv: one row per query, in the CSV
    columns of a JMeter results file (a subset), so the report scripts read
    it like before. run-test.py merges the files into results/results.csv.
    The URL is not written: the XMLA URL carries the access token.

Run
    Started by scripts/4-run/run-test.py; not meant to be run by hand.
"""
from __future__ import annotations

import csv
import itertools
import json
import logging
import os
import random
import re
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

import gevent
from locust import FastHttpUser, events, task
from locust.contrib.fasthttp import insecure_ssl_context_factory
from locust.exception import StopUser
from locust.runners import MasterRunner, WorkerRunner

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import pgwire  # noqa: E402  (imported after gevent patched the socket module)

log = logging.getLogger("atscale-loadtest")

SOAP_HEADERS = {"Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": "urn:schemas-microsoft-com:xml-analysis:Execute"}
QUERY_ID = re.compile(r"<[\w]*:?queryId[^>]*>([0-9a-fA-F-]{36})<")
FAULT = re.compile(r"<faultstring>(.*?)</faultstring>", re.S)
SAMPLE_COLUMNS = ["timeStamp", "elapsed", "label", "responseCode", "responseMessage", "threadName", "dataType",
                  "success", "failureMessage", "bytes", "sentBytes", "grpThreads", "allThreads", "atscale_query_id"]
DEFAULT_TIMEOUT_SEC = 300
FLUSH_EVERY_SEC = 2.0
END_POLL_SEC = 1.0
PROGRESS_EVERY_SEC = 15.0


def _json_env(name: str) -> dict:
    raw = os.environ.get(name, "")
    try:
        value = json.loads(raw) if raw else {}
    except ValueError as exc:
        raise SystemExit(f"{name} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object")
    return value


def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    try:
        value = float(raw) if raw else default
    except ValueError as exc:
        raise SystemExit(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise SystemExit(f"{name} must be more than 0, got {raw!r}")
    return value


# ------------------------------------------------------------- plan

class Plan:
    """The stage plan with every request body filled in, ready to send."""

    def __init__(self, path: Path, flags: dict, overrides: dict, cycles: str) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("format") != "atscale-locust-plan/1":
            raise SystemExit(f"{path}: not a plan of scripts/3-generate/generate-plans.py")
        self.stage_id: str = data["stage_id"]
        self.thread_group: str = data["thread_group"]
        self.users: int = int(data["users"])
        self.cycles: int = int(cycles) if cycles else int(data.get("cycles", 1))
        self.think = (float(data["think_min_sec"]), float(data["think_max_sec"]))
        self.ramp_up_sec = float(data.get("ramp_up_sec") or 0)
        self.flags = {name: str(flags.get(name, spec["default"])).lower() for name, spec in data["flags"].items()}
        self.sql_settings = [(s["setting"], self.flags[s["flag"]]) for s in data.get("sql_settings", [])]
        self.values = self._values(data, overrides)
        self.queries = [self._request(q, data) for q in data["queries"]]
        self.has_sql = any(q["language"] == "SQL" for q in self.queries)

    @staticmethod
    def _values(data: dict, overrides: dict) -> dict[str, str]:
        values: dict[str, str] = {}
        for t in data["targets"]:
            sfx = f"_{t['n']}" if data["multi_target"] else ""
            values[f"CatalogName{sfx}"] = str(overrides.get(f"CatalogName{sfx}") or t["catalog"])
            values[f"ModelName{sfx}"] = str(overrides.get(f"ModelName{sfx}") or t["model"])
        values["Label"] = str(overrides.get("Label") or data.get("label", ""))
        return values

    def _fill(self, body: str, quote) -> str:
        for name, value in {**self.values, **self.flags}.items():
            body = body.replace(f"${{{name}}}", quote(value))
        return body

    def _request(self, q: dict, data: dict) -> dict:
        sfx = f"_{q['target']}" if data["multi_target"] else ""
        catalog, model = self.values[f"CatalogName{sfx}"], self.values[f"ModelName{sfx}"]
        # The label format of the JMeter plans: build-report.py reads the
        # language, the catalog and the model from it.
        label = (f"Q{q['seq']:02d} {q['language']} {(q.get('source_id') or '')[:8] or q['filename']}"
                 f" - Label: {self.values['Label']} - Catalog: {catalog} - Model: {model}"
                 f" - Threads: {self.users} - Loops: {self.cycles}")
        if q["language"] == "SQL":
            return {"language": "SQL", "label": label, "sql": self._fill(q["body"], lambda v: v.replace('"', '""'))}
        return {"language": q["language"], "label": label, "body": self._fill(q["body"], escape).encode("utf-8")}


# ------------------------------------------------------------- sample file

class SampleWriter:
    """One CSV file per Locust process; flushed every few seconds and at the end."""

    def __init__(self, parts_dir: Path) -> None:
        parts_dir.mkdir(parents=True, exist_ok=True)
        self.path = parts_dir / f"samples-{os.getpid()}.csv"
        self._file = self.path.open("w", newline="", encoding="utf-8")
        self._csv = csv.writer(self._file)
        self._csv.writerow(SAMPLE_COLUMNS)
        self._last_flush = time.monotonic()

    def write(self, row: dict) -> None:
        self._csv.writerow([row.get(c, "") for c in SAMPLE_COLUMNS])
        if time.monotonic() - self._last_flush >= FLUSH_EVERY_SEC:
            self.flush()

    def flush(self) -> None:
        if not self._file.closed:
            self._file.flush()
            self._last_flush = time.monotonic()

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()


PLAN: Plan | None = None
WRITER: SampleWriter | None = None
TIMEOUT_SEC = _positive_float("LOADTEST_TIMEOUT_SEC", DEFAULT_TIMEOUT_SEC)
INSECURE = os.environ.get("LOADTEST_INSECURE") == "1"
UI_MODE = os.environ.get("LOADTEST_UI") == "1"
UI_LINGER_SEC = _positive_float("LOADTEST_UI_LINGER_SEC", 600.0)
PROCESSES = max(1, int(os.environ.get("LOADTEST_PROCESSES") or 1))
USER_NUMBERS = itertools.count(1)
ACTIVE_USERS = 0  # users of this process past their start delay and not yet done (JMeter's allThreads)


def _endpoint() -> tuple[str, str]:
    """(scheme://host[:port], path?query) of XMLA_ENDPOINT. Empty for a SQL-only plan."""
    url = os.environ.get("XMLA_ENDPOINT", "")
    if not url:
        return "", ""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SystemExit("XMLA_ENDPOINT must be an http:// or https:// URL")
    return f"{parts.scheme}://{parts.netloc}", parts.path + (f"?{parts.query}" if parts.query else "")


def _proxy() -> tuple[str | None, int | None]:
    url = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    if not url:
        return None, None
    parts = urlsplit(url if "://" in url else f"http://{url}")
    if parts.username:
        raise SystemExit("HTTPS_PROXY with a user name and password is not supported")
    return parts.hostname, parts.port or 8080


def _ssl_context_factory():
    if INSECURE:
        return insecure_ssl_context_factory
    cafile = os.environ.get("CA_BUNDLE") or None
    if cafile is None:
        try:
            import certifi  # installed with Locust (requests)
            cafile = certifi.where()
        except ImportError:
            cafile = None  # the system trust store

    def factory() -> ssl.SSLContext:
        return gevent.ssl.create_default_context(cafile=cafile)
    return factory


@events.init.add_listener
def _on_init(environment, **_kwargs) -> None:
    global PLAN, WRITER
    plan_path = os.environ.get("LOADTEST_PLAN", "")
    if not plan_path:
        raise SystemExit("LOADTEST_PLAN is not set: start the run with scripts/4-run/run-test.py")
    PLAN = Plan(Path(plan_path), _json_env("LOADTEST_FLAGS"), _json_env("LOADTEST_VARS"), os.environ.get("LOADTEST_CYCLES", ""))
    if not isinstance(environment.runner, WorkerRunner):
        environment.events.spawning_complete.add_listener(lambda user_count: gevent.spawn(_end_when_users_done, environment))
    if isinstance(environment.runner, MasterRunner):
        return  # the master of a --processes run sends no queries and writes no samples
    WRITER = SampleWriter(Path(os.environ.get("LOADTEST_PARTS_DIR", "results/parts")))


@events.quitting.add_listener
def _on_quit(**_kwargs) -> None:
    if WRITER is not None:
        WRITER.close()


@events.test_stop.add_listener
def _on_stop(**_kwargs) -> None:
    if WRITER is not None:
        WRITER.flush()


def _end_when_users_done(environment) -> None:
    """Print progress, and end the run when every user has finished its
    sequence (the plan's cycles). Locust does not end a run on its own when
    its users stop. A --duration run (cycles 0) ends on Locust's run time."""
    if PLAN is None:
        return
    runner = environment.runner
    last = time.monotonic()
    while PLAN.cycles == 0 or runner.user_count > 0:
        gevent.sleep(END_POLL_SEC)
        if time.monotonic() - last >= PROGRESS_EVERY_SEC:
            last = time.monotonic()
            total = environment.stats.total
            log.info("%d users running, %d queries done, %d failed", runner.user_count, total.num_requests, total.num_failures)
    log.info("All %d users finished their queries.", PLAN.users)
    if UI_MODE:
        # Locust's --autoquit acts only when --run-time ends, so close the UI here.
        runner.stop()
        log.info("The web UI stays open for %.0f s (Ctrl+C closes it now); then the report is built.", UI_LINGER_SEC)
        gevent.sleep(UI_LINGER_SEC)
    runner.quit()
    if UI_MODE and environment.web_ui is not None:
        environment.web_ui.stop()


# ------------------------------------------------------------- the user

class AtScaleUser(FastHttpUser):
    """One BI user: every query of the plan in order, one at a time."""

    host, xmla_path = _endpoint()
    host = host or "http://localhost"  # SQL-only plan: no XMLA request is sent
    network_timeout = TIMEOUT_SEC
    connection_timeout = min(TIMEOUT_SEC, 60.0)
    max_retries = 0
    insecure = INSECURE
    concurrency = 1  # one request at a time per user, like a BI client
    ssl_context_factory = staticmethod(_ssl_context_factory())
    proxy_host, proxy_port = _proxy()

    def on_start(self) -> None:
        self.number = next(USER_NUMBERS)
        self.thread_name = f"{PLAN.thread_group} {os.getpid()}-{self.number}"
        self.sql: pgwire.Connection | None = None
        self.active = False

    def _start_delay(self) -> float:
        """Seconds this user waits before its first query: its place in the ramp-up.
        Locust hands users to the worker processes in turn, so the global index
        is (local number - 1) * processes + worker index."""
        if PLAN.users <= 1 or PLAN.ramp_up_sec <= 0:
            return 0.0
        worker = getattr(self.environment.runner, "worker_index", 0) if PROCESSES > 1 else 0
        index = (self.number - 1) * PROCESSES + worker
        return min(index, PLAN.users - 1) * PLAN.ramp_up_sec / PLAN.users

    def on_stop(self) -> None:
        global ACTIVE_USERS
        if self.active:
            ACTIVE_USERS -= 1
            self.active = False
        if self.sql is not None:
            self.sql.close()

    @task
    def run_queries(self) -> None:
        global ACTIVE_USERS
        gevent.sleep(self._start_delay())
        ACTIVE_USERS += 1
        self.active = True
        cycle = 0
        while PLAN.cycles == 0 or cycle < PLAN.cycles:
            for query in PLAN.queries:
                self._pause()
                if query["language"] == "SQL":
                    self._sql(query)
                else:
                    self._xmla(query)
            cycle += 1
        raise StopUser()

    def _pause(self) -> None:
        low, high = PLAN.think
        if high > 0:
            gevent.sleep(low if low == high else random.uniform(low, high))

    @staticmethod
    def _users() -> int:
        return ACTIVE_USERS

    def _record(self, query: dict, *, start: float, elapsed_ms: float, ok: bool, code: str, message: str,
                size: int, sent: int, query_id: str = "") -> None:
        users = self._users()
        WRITER.write({
            "timeStamp": int(start * 1000), "elapsed": int(round(elapsed_ms)), "label": query["label"],
            "responseCode": code, "responseMessage": message, "threadName": self.thread_name, "dataType": "text",
            "success": "true" if ok else "false", "failureMessage": "" if ok else message, "bytes": size,
            "sentBytes": sent, "grpThreads": users, "allThreads": users, "atscale_query_id": query_id,
        })

    def _xmla(self, query: dict) -> None:
        with self.client.post(self.xmla_path, data=query["body"], headers=SOAP_HEADERS, name=query["label"],
                              catch_response=True) as resp:
            meta = resp.request_meta
            text = (resp.text or "") if resp.status_code else ""
            match = QUERY_ID.search(text)
            if resp.status_code == 200 and "soap:Fault" not in text and "faultcode" not in text:
                ok, code, message = True, "200", "OK"
                resp.success()
            else:
                ok = False
                fault = FAULT.search(text)
                if resp.status_code == 0:
                    code = f"Non HTTP response code: {type(resp.error).__name__}"
                    message = str(resp.error)[:300] or "no response"
                else:
                    code = str(resp.status_code)
                    message = fault.group(1).strip()[:300] if fault else f"HTTP {resp.status_code}"
                resp.failure(message)
        self._record(query, start=meta["start_time"], elapsed_ms=meta["response_time"], ok=ok, code=code,
                     message=message, size=meta.get("response_length") or 0, sent=len(query["body"]),
                     query_id=match.group(1) if match else "")

    def _sql_connection(self) -> pgwire.Connection:
        if self.sql is None or self.sql.closed:
            self.sql = pgwire.Connection(os.environ.get("SQL_ENDPOINT", ""), os.environ.get("SQL_USER", ""),
                                         os.environ.get("SQL_PAT", ""), min(TIMEOUT_SEC, 60.0), INSECURE)
            for setting, value in PLAN.sql_settings:
                try:
                    self.sql.query(f"set {setting} = {value}", 60.0)
                except pgwire.PgError as exc:
                    log.warning("SQL session setting %s = %s failed: %s. The cache mode may not reach SQL queries.",
                                setting, value, exc)
        return self.sql

    def _sql(self, query: dict) -> None:
        start = time.time()
        started = time.perf_counter()
        exc: Exception | None = None
        rows = size = 0
        try:
            rows, size = self._sql_connection().query(query["sql"], TIMEOUT_SEC)
            code, message = "200", f"{rows} rows"
        except pgwire.PgError as e:
            exc, code, message = e, "SQL error", str(e)[:300]
        except TimeoutError as e:
            exc, code, message = e, "Non HTTP response code: TimeoutError", f"no answer within {TIMEOUT_SEC:g}s"
        except (OSError, ValueError) as e:
            exc, code, message = e, f"Non HTTP response code: {type(e).__name__}", str(e)[:300]
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.environment.events.request.fire(request_type="SQL", name=query["label"], response_time=elapsed_ms,
                                             response_length=size, exception=exc, context={}, start_time=start)
        self._record(query, start=start, elapsed_ms=elapsed_ms, ok=exc is None, code=code, message=message,
                     size=size, sent=len(query["sql"].encode("utf-8")))
