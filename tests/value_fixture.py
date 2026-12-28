"""Synthetic archived runs for the value report.

Purpose
    Write run folders in the shape process-results.py archives (run-info.json,
    run-window.json, results.csv, query-diagnostics.jsonl), with made-up but
    plausible timings: the warehouse alone slows down as users grow, the
    aggregate runs stay flat, the warm-up run starts without aggregates.
    Used by tests/test_value_report.py and to build examples/5-value-synthetic/.

Inputs
    A target folder and a list of (kind, users) slots.

Outputs
    One folder per slot, named like an archived run.

Run
    python3 tests/value_fixture.py <out folder>     writes the full suite of runs
"""
from __future__ import annotations

import csv
import json
import random
import sys
import uuid
from pathlib import Path

SET = "synthetic_set"
QUERIES = [(f"1a2b3c{i:02d}", base) for i, base in enumerate([2400, 5200, 8800, 3100, 12500, 1800, 6400, 9900], 1)]
COLUMNS = ["timeStamp", "elapsed", "label", "responseCode", "responseMessage", "threadName", "dataType", "success",
           "failureMessage", "bytes", "sentBytes", "grpThreads", "allThreads", "atscale_query_id"]
FULL_SUITE = [("warmup", 1), ("noaggs", 1), ("noaggs", 10), ("nocache", 1), ("nocache", 10), ("nocache", 50), ("cache", 50)]


def _timing(kind: str, users: int, base: float, progress: float, rng: random.Random) -> tuple[float, bool, bool]:
    """(client ms, used aggregate, cache hit) for one query execution."""
    jitter = rng.uniform(0.9, 1.15)
    if kind == "noaggs":
        return base * (1 + 0.09 * (users - 1)) * jitter, False, False
    agg_ms = 180 + base * 0.04
    if kind == "warmup" and rng.random() > progress:
        return base * jitter, False, False
    if kind == "cache" and rng.random() < 0.6:
        return 60 * jitter, True, True
    return agg_ms * (1 + 0.004 * (users - 1)) * jitter, True, False


def _diag(qid: str, elapsed: float, used_agg: bool, cache_hit: bool, start_ms: int) -> dict:
    outbound = 0.0 if cache_hit else elapsed * 0.82
    return {"queryId": qid, "status": "successful", "startTime": start_ms, "duration": elapsed * 0.95,
            "warehouse_wait_ms": 5.0, "optimization": (["CACHE"] if cache_hit else []) + (["AGGS"] if used_agg else []),
            "events": [{"name": "Inbound Query", "duration": 4.0}, {"name": "Planning", "duration": 25.0},
                       {"name": "Outbound", "duration": outbound}, {"name": "Result Processing", "duration": 8.0}]}


def write_run(root: Path, kind: str, users: int, hour: int, seed: int = 7) -> Path:
    rng = random.Random(f"{seed}-{kind}-{users}")
    mode = "nocache" if kind == "warmup" else kind
    label = "warmup-nocache" if kind == "warmup" else mode
    stage = f"loadtest-{users}u"
    folder = root / f"20261218-{hour:02d}00_{SET}_{stage}-allqueries_{label}"
    folder.mkdir(parents=True, exist_ok=True)
    start = 1_797_580_800_000 + hour * 3_600_000
    rows, diags, n = [], [], users * len(QUERIES)
    for u in range(users):
        for i, (qid_text, base) in enumerate(QUERIES):
            idx = u * len(QUERIES) + i
            elapsed, used_agg, hit = _timing(kind, users, base, idx / n, rng)
            qid = str(uuid.UUID(int=rng.getrandbits(128)))
            ts = start + idx * 400
            rows.append({"timeStamp": ts, "elapsed": round(elapsed), "success": "true", "atscale_query_id": qid,
                         "label": f"Q{i + 1:02d} MDX {qid_text} - Label: Dashboard {i + 1} - Catalog: Sales - Model: Internet Sales",
                         "responseCode": 200, "responseMessage": "OK", "threadName": f"{stage} - synthetic {u + 1}-1",
                         "dataType": "text", "failureMessage": "", "bytes": 4000, "sentBytes": 900,
                         "grpThreads": users, "allThreads": users})
            diags.append(_diag(qid, elapsed, used_agg, hit, ts))
    with (folder / "results.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (folder / "query-diagnostics.jsonl").write_text("".join(json.dumps(d) + "\n" for d in diags), encoding="utf-8")
    window = {"start": f"2026-12-18T{hour:02d}:00:00Z", "end": f"2026-12-18T{hour:02d}:20:00Z"}
    (folder / "run-window.json").write_text(json.dumps({**window, "mode": mode, "executor": "synthetic"}), encoding="utf-8")
    (folder / "run-info.json").write_text(json.dumps({"query_set": SET, "label": label, "stage_id": stage,
                                                      "run_window": window, "catalog": "Sales", "model": "Internet Sales"}),
                                          encoding="utf-8")
    return folder


def write_suite(root: Path, slots: list[tuple[str, int]] | None = None) -> list[Path]:
    return [write_run(root, kind, users, hour) for hour, (kind, users) in enumerate(slots or FULL_SUITE, start=8)]


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/value_fixture.py <out folder>")
    for path in write_suite(Path(sys.argv[1])):
        print(path)
