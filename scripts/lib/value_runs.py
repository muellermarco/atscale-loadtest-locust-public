"""Archived runs for the value report: find, select, load and measure them.

Purpose
    The value report compares runs of one query set across modes
    (noaggs, nocache, cache, warm-up) and user counts. This module reads
    run folders in results-archive/, picks the latest run per slot
    (kind, users), and computes the per-run and per-query numbers.
    It has no side effects and talks to nothing but the file system.

Inputs
    Run folders written by scripts/5-report/process-results.py:
    run-info.json, run-window.json, results.csv, query-diagnostics.jsonl (optional).

Outputs
    RunMeta / Run objects and plain dicts of numbers.

Run
    Imported by scripts/5-report/build-value-report.py and scripts/lib/lt_value.py.
"""
from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

MODES = ("cache", "nocache", "noaggs")
# The runs of `loadtest suite value`, and the ones the value report looks for.
SUITE_USERS = (1, 10, 50)
SUITE_NOAGGS_USERS = (1, 10)
CACHE_USERS = 50
WARMUP_PREFIX = "warmup"
_STAGE = re.compile(r"^loadtest-(\d+)u(-burst)?$")
# Sample labels start "Q07 MDX <id> - ...": <id> is the query's id in the set, the same in every plan.
_LABEL_ID = re.compile(r"^Q\d+ (?:MDX|DAX|SQL) (\S+)")
_LABEL_TEXT = re.compile(r"^Q\d+ ((?:MDX|DAX|SQL) \S+)(?: - Label: (.*?))?(?: - Catalog: .*)?$")


@dataclass(frozen=True)
class RunMeta:
    path: Path
    mode: str
    warmup: bool
    users: int
    burst: bool
    query_set: str | None
    started: str

    @property
    def kind(self) -> str:
        """warmup, cache, nocache or noaggs."""
        return WARMUP_PREFIX if self.warmup else self.mode

    @property
    def slot(self) -> tuple[str, int]:
        return (self.kind, self.users)


@dataclass
class Run:
    meta: RunMeta
    samples: list[dict] = field(default_factory=list)
    diagnostics: dict[str, dict] = field(default_factory=dict)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_meta(path: Path) -> RunMeta | None:
    """Metadata of one run folder; None if it is not a load stage run (e.g. smoketest, no run-info.json)."""
    info = _read_json(path / "run-info.json")
    if not info:
        return None
    m = _STAGE.match(info.get("stage_id") or "")
    if not m:
        return None
    label = (info.get("label") or "").strip().lower()
    mode = _read_json(path / "run-window.json").get("mode") or (label if label in MODES else "cache")
    if mode not in MODES:
        return None
    window = info.get("run_window") or {}
    return RunMeta(path=path, mode=mode, warmup=label.startswith(WARMUP_PREFIX), users=int(m.group(1)),
                   burst=bool(m.group(2)), query_set=info.get("query_set"), started=window.get("start") or "")


def belongs_to(meta: RunMeta, set_name: str) -> bool:
    """Same rule as lt_sets.runs_of: run-info.json names the set; older runs only the folder name."""
    return meta.query_set == set_name or (not meta.query_set and f"_{set_name}_" in meta.path.name)


def find_runs(archive_dir: Path, set_name: str) -> list[RunMeta]:
    metas = []
    for info_path in sorted(archive_dir.glob("*/run-info.json")):
        meta = read_meta(info_path.parent)
        if meta and belongs_to(meta, set_name):
            metas.append(meta)
    return metas


def select(found: list[RunMeta], explicit: list[RunMeta]) -> tuple[dict[tuple[str, int], RunMeta], list[RunMeta]]:
    """Latest run per (kind, users); runs named by the user win over the automatic pick.
    Burst stages measure arrival, not scale: they are left out and returned as the second value."""
    chosen: dict[tuple[str, int], RunMeta] = {}
    skipped = [m for m in found + explicit if m.burst]
    for meta in sorted((m for m in found if not m.burst), key=lambda m: m.started):
        chosen[meta.slot] = meta
    for meta in explicit:
        if not meta.burst:
            chosen[meta.slot] = meta
    return chosen, skipped


# ------------------------------------------------------------- loading

def query_id(label: str) -> str:
    m = _LABEL_ID.match(label or "")
    return m.group(1) if m else (label or "?")


def query_text(label: str) -> str:
    """Short, readable name of a query: 'MDX 1a2b3c01 (InteractiveRun)'."""
    m = _LABEL_TEXT.match(label or "")
    if not m:
        return (label or "?")[:80]
    return f"{m.group(1)} ({m.group(2)})" if m.group(2) else m.group(1)


def _read_samples(path: Path) -> list[dict]:
    samples = []
    if not path.is_file():
        return samples
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                elapsed = float(row.get("elapsed") or "nan")
                ts = int(row.get("timeStamp") or 0)
            except ValueError:
                continue
            if math.isnan(elapsed):
                continue
            label = row.get("label") or ""
            samples.append({"qid": query_id(label), "name": query_text(label), "elapsed": elapsed, "ts": ts,
                            "success": (row.get("success") or "").strip().lower() == "true",
                            "atscale_id": (row.get("atscale_query_id") or "").strip()})
    return samples


def _read_diagnostics(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not path.is_file():
        return out
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("queryId"):
                out[rec["queryId"]] = rec
    return out


def load(meta: RunMeta) -> Run:
    return Run(meta=meta, samples=_read_samples(meta.path / "results.csv"),
               diagnostics=_read_diagnostics(meta.path / "query-diagnostics.jsonl"))


# ------------------------------------------------------------- measures

def percentile(values: list[float], pct: float) -> float | None:
    """Nearest rank, as build-report.py computes it."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, min(len(s) - 1, round(pct / 100 * (len(s) - 1))))]


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def outbound_ms(rec: dict) -> float | None:
    for event in rec.get("events") or []:
        if event.get("name") == "Outbound":
            return event.get("duration")
    return None


def used_aggregate(rec: dict) -> bool:
    return "AGGS" in (rec.get("optimization") or [])


def stats(run: Run) -> dict:
    ok = [s["elapsed"] for s in run.samples if s["success"]]
    n = len(run.samples)
    matched = [run.diagnostics[s["atscale_id"]] for s in run.samples if s["atscale_id"] in run.diagnostics]
    return {"samples": n, "errors": n - len(ok), "error_pct": (100.0 * (n - len(ok)) / n) if n else None,
            "mean": _mean(ok), "p50": percentile(ok, 50), "p95": percentile(ok, 95),
            "diagnosed": len(matched),
            "agg_rate": (sum(1 for d in matched if used_aggregate(d)) / len(matched)) if matched else None}


def per_query(run: Run, measure: str = "elapsed") -> dict[str, float]:
    """Mean per query id of successful samples: measure 'elapsed' (client) or 'outbound' (AtScale)."""
    values: dict[str, list[float]] = {}
    for s in run.samples:
        if not s["success"]:
            continue
        if measure == "elapsed":
            v = s["elapsed"]
        else:
            rec = run.diagnostics.get(s["atscale_id"])
            v = outbound_ms(rec) if rec else None
        if v is not None:
            values.setdefault(s["qid"], []).append(v)
    return {q: sum(v) / len(v) for q, v in values.items()}


def query_names(*runs: Run) -> dict[str, str]:
    names: dict[str, str] = {}
    for run in runs:
        for s in run.samples:
            names.setdefault(s["qid"], s["name"])
    return names


def compare(before: dict[str, float], after: dict[str, float]) -> dict | None:
    """Per-query saving after - before over the query ids both runs have. Negative savings stay in."""
    common = sorted(set(before) & set(after))
    if not common:
        return None
    rows = [{"qid": q, "before": before[q], "after": after[q], "saved": before[q] - after[q]} for q in common]
    total_before = sum(r["before"] for r in rows)
    total_after = sum(r["after"] for r in rows)
    return {"matched": len(rows), "rows": rows, "total_before": total_before, "total_after": total_after,
            "total_saved": total_before - total_after, "mean_saved": (total_before - total_after) / len(rows),
            "speedup": (total_before / total_after) if total_after > 0 else None,
            "slower_with_atscale": sum(1 for r in rows if r["saved"] < 0)}


def agg_curve(run: Run, buckets: int = 10) -> list[dict]:
    """Aggregate hit rate over the run, in equal slices of the diagnosed samples (time order)."""
    diag = sorted(((s["ts"], run.diagnostics[s["atscale_id"]]) for s in run.samples if s["atscale_id"] in run.diagnostics),
                  key=lambda x: x[0])
    if len(diag) < buckets:
        buckets = len(diag)
    out = []
    for i in range(buckets):
        part = diag[i * len(diag) // buckets:(i + 1) * len(diag) // buckets]
        if part:
            out.append({"slice": i + 1, "queries": len(part), "agg_rate": sum(1 for _, d in part if used_aggregate(d)) / len(part)})
    return out
