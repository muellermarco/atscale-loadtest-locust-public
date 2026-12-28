#!/usr/bin/env python3
"""Build the AtScale value report: compare archived runs of one query set.

Purpose
    Show what AtScale adds beyond raw latency, from runs in results-archive/:
    - user wait time saved by aggregates: the same queries at the same user
      count with --mode noaggs (warehouse only) and --mode nocache (aggregates,
      no result cache), matched per query id;
    - warehouse query time saved: AtScale's Outbound phase, same pairing;
    - stable query times as users grow: P95 of the nocache runs at 1 to 50 users;
    - in the appendix: aggregate hit rate, first touch against warm, error
      rates and the 10 queries that saved the most.
    A section without the runs it needs says "not measured" and names the
    command that fills it. Nothing is estimated in place of a missing run.

Inputs
    --set NAME           query set (default QUERY_SET in config/.env)
    run folders          optional; they win over the automatic pick (the latest
                         run per mode and user count of the set)
    config/.env          VALUE_QUERIES_PER_DAY, VALUE_WORKING_DAYS (250),
                         VALUE_WAREHOUSE_EUR_PER_HOUR, VALUE_CURRENT_P95 and
                         VALUE_CURRENT_LABEL, VALUE_STABILITY_MAX_RATIO (1.5),
                         VALUE_MAX_ERROR_PCT (1); flags of the same name override them
    results/baseline-query-volume.json   real query volume (baseline-query-volume.py),
                         used when VALUE_QUERIES_PER_DAY is empty

Outputs
    results-archive/value_<YYYYMMDD-HHMM>_<set>/value-report.html (self-contained)
    and value-summary.json (every number of the report).

Run
    loadtest value [<run folder> ...]
    python3 scripts/5-report/build-value-report.py --set <set> [<run folder> ...]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import _env  # noqa: E402
import value_runs as vr  # noqa: E402

REPO_ROOT = _env.REPO_ROOT
ARCHIVE_DIR = REPO_ROOT / "results-archive"
BASELINE_JSON = REPO_ROOT / "results" / "baseline-query-volume.json"
LOGO_SVG = REPO_ROOT / "docs" / "img" / "AtScale_Logo_Black_Cobalt.svg"
TOP_QUERIES = 10
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s)?\s*$", re.I)

# AtScale Brand System 2026 colours. Series colours checked with the dataviz
# palette validator on Warm White: no fail; Violet is below 3:1, so every
# line carries a direct label and the appendix has the numbers as tables.
COBALT, VERMILLION, VIOLET = "#0000F4", "#FF3B35", "#CC7CFF"
INK, WARM_WHITE, SNOW_GREY, MUTED = "#161616", "#FCF6F4", "#EEE7E5", "#5c5957"
SERIES = {"nocache": ("With AtScale aggregates", COBALT),
          "noaggs": ("Warehouse only, no AtScale aggregates", VERMILLION),
          "cache": ("With aggregates and result cache", VIOLET)}
# Short names for the line ends of the chart; the legend has the full names.
SHORT = {"nocache": "With aggregates", "noaggs": "Warehouse only", "cache": "With result cache"}


# ------------------------------------------------------------- settings

@dataclass
class Settings:
    queries_per_day: float | None
    queries_per_day_source: str
    working_days: float
    eur_per_hour: float | None
    current_p95_ms: float | None
    current_label: str
    max_ratio: float
    max_error_pct: float


def parse_duration_ms(text: str) -> float:
    """'12s', '800ms', '12' (seconds) -> milliseconds. Raises ValueError."""
    m = _DURATION.match(text or "")
    if not m:
        raise ValueError(f"{text!r}: use a time like 12s or 800ms")
    value = float(m.group(1))
    return value if (m.group(2) or "s").lower() == "ms" else value * 1000.0


def _positive(name: str, text: str | None, default: float | None) -> float | None:
    if text is None or not str(text).strip():
        return default
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {text!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be more than 0, got {text!r}")
    return value


def queries_per_day_from_baseline(path: Path) -> float | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        days = float((data.get("window") or {}).get("days") or 0)
        count = float(data.get("query_count") or 0)
    except (OSError, ValueError, TypeError):
        return None
    return count / days if days > 0 and count > 0 else None


def load_settings(args: argparse.Namespace) -> Settings:
    def pick(flag, key):
        return flag if flag is not None else os.environ.get(key, "")
    qpd = _positive("VALUE_QUERIES_PER_DAY", pick(args.queries_per_day, "VALUE_QUERIES_PER_DAY"), None)
    source = "VALUE_QUERIES_PER_DAY" if qpd else ""
    if qpd is None:
        qpd = queries_per_day_from_baseline(args.baseline)
        source = f"{vr_rel(args.baseline)} (AtScale query log)" if qpd else ""
    current = pick(args.current_p95, "VALUE_CURRENT_P95").strip()
    return Settings(
        queries_per_day=qpd, queries_per_day_source=source,
        working_days=_positive("VALUE_WORKING_DAYS", pick(args.working_days, "VALUE_WORKING_DAYS"), 250.0),
        eur_per_hour=_positive("VALUE_WAREHOUSE_EUR_PER_HOUR", pick(args.eur_per_hour, "VALUE_WAREHOUSE_EUR_PER_HOUR"), None),
        current_p95_ms=parse_duration_ms(current) if current else None,
        current_label=pick(args.current_label, "VALUE_CURRENT_LABEL").strip() or "Current solution today",
        max_ratio=_positive("VALUE_STABILITY_MAX_RATIO", pick(args.max_ratio, "VALUE_STABILITY_MAX_RATIO"), 1.5),
        max_error_pct=_positive("VALUE_MAX_ERROR_PCT", pick(args.max_error_pct, "VALUE_MAX_ERROR_PCT"), 1.0),
    )


def vr_rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


# ------------------------------------------------------------- numbers

def hint(kind: str, users: int) -> str:
    if kind == vr.WARMUP_PREFIX:
        return f"loadtest run {users}u --mode nocache --label warmup-nocache"
    return f"loadtest run {users}u --mode {kind}"


def missing_runs(runs: dict) -> list[dict]:
    wanted = ([(vr.WARMUP_PREFIX, 1)] + [("noaggs", u) for u in vr.SUITE_NOAGGS_USERS]
              + [("nocache", u) for u in vr.SUITE_USERS] + [("cache", vr.CACHE_USERS)])
    return [{"kind": k, "users": u, "command": hint(k, u)} for k, u in wanted if (k, u) not in runs]


def stage_table(runs: dict) -> list[dict]:
    order = {vr.WARMUP_PREFIX: 0, "noaggs": 1, "nocache": 2, "cache": 3}
    rows = []
    for (kind, users), run in sorted(runs.items(), key=lambda kv: (order[kv[0][0]], kv[0][1])):
        rows.append({"kind": kind, "users": users, "folder": vr_rel(run.meta.path), "started": run.meta.started,
                     **vr.stats(run)})
    return rows


def savings(runs: dict) -> dict[int, dict]:
    """Per user count with a noaggs and a nocache run: wait and warehouse savings."""
    out = {}
    for users in sorted(u for k, u in runs if k == "noaggs" and ("nocache", u) in runs):
        before, after = runs[("noaggs", users)], runs[("nocache", users)]
        out[users] = {"wait": vr.compare(vr.per_query(before), vr.per_query(after)),
                      "warehouse": vr.compare(vr.per_query(before, "outbound"), vr.per_query(after, "outbound"))}
    return out


def stability(table: list[dict], settings: Settings) -> dict | None:
    points = [r for r in table if r["kind"] == "nocache" and r["p95"] is not None]
    if len(points) < 2:
        return None
    base, top = points[0], points[-1]
    ratio = top["p95"] / base["p95"] if base["p95"] else None
    worst_errors = max(r["error_pct"] or 0.0 for r in points)
    noaggs = [r for r in table if r["kind"] == "noaggs" and r["p95"] is not None]
    noaggs_ratio = (noaggs[-1]["p95"] / noaggs[0]["p95"]) if len(noaggs) >= 2 and noaggs[0]["p95"] else None
    return {"base_users": base["users"], "top_users": top["users"], "base_p95": base["p95"], "top_p95": top["p95"],
            "ratio": ratio, "max_ratio": settings.max_ratio, "worst_error_pct": worst_errors,
            "max_error_pct": settings.max_error_pct,
            "passed": ratio is not None and ratio <= settings.max_ratio and worst_errors <= settings.max_error_pct,
            "noaggs_ratio": noaggs_ratio,
            "noaggs_users": (noaggs[0]["users"], noaggs[-1]["users"]) if len(noaggs) >= 2 else None}


def extrapolate(headline: dict | None, settings: Settings) -> dict | None:
    if not headline or not headline.get("wait") or not settings.queries_per_day:
        return None
    per_year = settings.queries_per_day * settings.working_days
    out = {"queries_per_day": settings.queries_per_day, "source": settings.queries_per_day_source,
           "working_days": settings.working_days, "queries_per_year": per_year,
           "mean_wait_saved_ms": headline["wait"]["mean_saved"],
           "wait_hours_per_year": per_year * headline["wait"]["mean_saved"] / 3_600_000}
    wh = headline.get("warehouse")
    if wh:
        out["mean_warehouse_saved_ms"] = wh["mean_saved"]
        out["warehouse_hours_per_year"] = per_year * wh["mean_saved"] / 3_600_000
        if settings.eur_per_hour:
            out["eur_per_hour"] = settings.eur_per_hour
            out["warehouse_eur_per_year"] = out["warehouse_hours_per_year"] * settings.eur_per_hour
    return out


def top_queries(runs: dict, saving: dict | None, users: int | None) -> list[dict]:
    if not saving or not saving.get("wait"):
        return []
    names = vr.query_names(runs[("noaggs", users)], runs[("nocache", users)])
    wh = {r["qid"]: r["saved"] for r in (saving.get("warehouse") or {}).get("rows", [])}
    rows = sorted(saving["wait"]["rows"], key=lambda r: r["saved"], reverse=True)[:TOP_QUERIES]
    return [{**r, "name": names.get(r["qid"], r["qid"]), "warehouse_saved": wh.get(r["qid"])} for r in rows]


def first_touch(table: list[dict]) -> dict | None:
    cold = next((r for r in table if r["kind"] == vr.WARMUP_PREFIX and r["users"] == 1), None)
    warm = next((r for r in table if r["kind"] == "nocache" and r["users"] == 1), None)
    if not cold or not warm:
        return None
    return {"cold": cold, "warm": warm}


def target_of(runs: dict) -> dict:
    for run in runs.values():
        info = json.loads((run.meta.path / "run-info.json").read_text(encoding="utf-8"))
        if info.get("catalog") or info.get("model"):
            return {"catalog": info.get("catalog"), "model": info.get("model")}
    return {"catalog": None, "model": None}


def build_summary(chosen: dict, skipped: list, settings: Settings, set_name: str) -> dict:
    if not any(kind == "nocache" for kind, _ in chosen):
        raise SystemExit(f"No nocache run of set {set_name} found: the value report needs at least one. "
                         "Run: loadtest suite value, or loadtest run 1u --mode nocache")
    runs = {slot: vr.load(meta) for slot, meta in chosen.items()}
    table = stage_table(runs)
    saved = savings(runs)
    head_users = min(saved) if saved else None
    headline = saved.get(head_users) if head_users is not None else None
    warmup = runs.get((vr.WARMUP_PREFIX, 1)) or runs.get(("nocache", 1))
    return {
        "query_set": set_name, "target": target_of(runs),
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "settings": asdict(settings), "runs": table,
        "skipped_burst_runs": [vr_rel(m.path) for m in skipped],
        "savings": {str(u): s for u, s in saved.items()}, "headline_users": head_users,
        "stability": stability(table, settings), "extrapolation": extrapolate(headline, settings),
        "first_touch": first_touch(table),
        "agg_curve": {"run": warmup.meta.kind if warmup else None, "slices": vr.agg_curve(warmup) if warmup else []},
        "top_queries": top_queries(runs, headline, head_users), "missing": missing_runs(runs),
    }


# ------------------------------------------------------------- formatting

def esc(value) -> str:
    return html.escape(str(value), quote=True)


def fmt_ms(v: float | None) -> str:
    if v is None:
        return "n/a"
    sign = "-" if v < 0 else ""
    v = abs(v)
    return f"{sign}{v:,.0f} ms" if v < 1000 else f"{sign}{v / 1000:,.1f} s"


def fmt_hours(h: float) -> str:
    if abs(h) < 1:
        return f"{h * 60:,.0f} minutes"
    return f"{h:,.0f} hours" if abs(h) >= 10 else f"{h:,.1f} hours"


def fmt_pct(v: float | None, digits: int = 0) -> str:
    return "n/a" if v is None else f"{v * 100:.{digits}f}%"


def fmt_num(v: float) -> str:
    return f"{v:,.0f}"


# ------------------------------------------------------------- charts

def _nice_step(top: float, ticks: int = 5) -> float:
    raw = max(top, 1.0) / ticks
    power = 10 ** len(str(int(raw))) / 10
    for mult in (1, 2, 2.5, 5, 10):
        if raw <= mult * power:
            return mult * power
    return 10 * power


def _series(table: list[dict]) -> dict[str, list[tuple[int, float]]]:
    out: dict[str, list[tuple[int, float]]] = {}
    for r in table:
        if r["kind"] in SERIES and r["p95"] is not None:
            out.setdefault(r["kind"], []).append((r["users"], r["p95"]))
    return out


def p95_chart(table: list[dict], settings: Settings) -> str:
    """P95 per user count, one line per mode, direct labels at the line ends."""
    series = _series(table)
    users = sorted({u for pts in series.values() for u, _ in pts})
    if not users:
        return ""
    w, h, left, right, top, bottom = 760, 340, 64, 250, 24, 48
    ymax_data = max([p for pts in series.values() for _, p in pts] + [settings.current_p95_ms or 0])
    step = _nice_step(ymax_data * 1.08)
    ymax = step * max(1, -(-ymax_data * 1.08 // step))
    xs = {u: left + (i + 0.5) * (w - left - right) / len(users) for i, u in enumerate(users)}

    def y(v: float) -> float:
        return top + (h - top - bottom) * (1 - v / ymax)

    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="P95 query time by number of users" class="chart">']
    tick = 0.0
    while tick <= ymax + 1e-9:
        parts.append(f'<line x1="{left}" x2="{w - right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" class="grid"/>'
                     f'<text x="{left - 8}" y="{y(tick) + 4:.1f}" class="axis" text-anchor="end">{esc(fmt_ms(tick))}</text>')
        tick += step
    for u, x in xs.items():
        parts.append(f'<text x="{x:.1f}" y="{h - bottom + 22}" class="axis" text-anchor="middle">{u} user{"s" if u != 1 else ""}</text>')
    if settings.current_p95_ms:
        cy = y(settings.current_p95_ms)
        parts.append(f'<line x1="{left}" x2="{w - right}" y1="{cy:.1f}" y2="{cy:.1f}" class="current"/>'
                     f'<text x="{w - right + 10}" y="{cy + 4:.1f}" class="label">{esc(settings.current_label)}: {esc(fmt_ms(settings.current_p95_ms))}</text>')
    parts += _series_marks(series, xs, y, w - right)
    parts.append("</svg>")
    return "".join(parts)


def _series_marks(series: dict, xs: dict, y, label_x: float) -> list[str]:
    parts, used_y = [], []
    for kind in ("noaggs", "cache", "nocache"):
        pts = series.get(kind)
        if not pts:
            continue
        name, color = SERIES[kind]
        path = " ".join(f"{'M' if i == 0 else 'L'}{xs[u]:.1f},{y(p):.1f}" for i, (u, p) in enumerate(pts))
        parts.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2"/>')
        for u, p in pts:
            parts.append(f'<circle cx="{xs[u]:.1f}" cy="{y(p):.1f}" r="5" fill="{color}" stroke="{WARM_WHITE}" stroke-width="2">'
                         f'<title>{esc(name)}, {u} users: P95 {esc(fmt_ms(p))}</title></circle>')
        ly = y(pts[-1][1]) + 4
        while any(abs(ly - other) < 16 for other in used_y):
            ly += 16
        used_y.append(ly)
        parts.append(f'<text x="{label_x + 10}" y="{ly:.1f}" class="label">{esc(SHORT[kind])}: '
                     f'{esc(fmt_ms(pts[-1][1]))}</text>')
    return parts


def agg_chart(slices: list[dict]) -> str:
    if not slices:
        return ""
    w, h, left, bottom, top = 560, 180, 44, 30, 12
    bw = (w - left) / len(slices)
    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Aggregate hit rate during the run" class="chart small">']
    for pct in (0, 50, 100):
        yy = top + (h - top - bottom) * (1 - pct / 100)
        parts.append(f'<line x1="{left}" x2="{w}" y1="{yy:.1f}" y2="{yy:.1f}" class="grid"/>'
                     f'<text x="{left - 6}" y="{yy + 4:.1f}" class="axis" text-anchor="end">{pct}%</text>')
    base = h - bottom
    for i, s in enumerate(slices):
        bh = (h - top - bottom) * s["agg_rate"]
        x = left + i * bw + 2
        bar_w = bw - 4
        r = min(4.0, bh, bar_w / 2)
        d = (f"M{x:.1f},{base} V{base - bh + r:.1f} Q{x:.1f},{base - bh:.1f} {x + r:.1f},{base - bh:.1f} "
             f"H{x + bar_w - r:.1f} Q{x + bar_w:.1f},{base - bh:.1f} {x + bar_w:.1f},{base - bh + r:.1f} V{base} Z")
        parts.append(f'<path d="{d}" fill="{COBALT}"><title>Part {s["slice"]} of the run: '
                     f'{esc(fmt_pct(s["agg_rate"]))} of {s["queries"]} queries used an aggregate</title></path>')
    parts.append(f'<text x="{left}" y="{h - 8}" class="axis">start of run</text>'
                 f'<text x="{w}" y="{h - 8}" class="axis" text-anchor="end">end of run</text></svg>')
    return "".join(parts)


# ------------------------------------------------------------- executive page

def headline_html(summary: dict) -> str:
    users = summary["headline_users"]
    wait = (summary["savings"].get(str(users)) or {}).get("wait") if users is not None else None
    stab = summary["stability"]
    if wait and wait["speedup"] and wait["speedup"] > 1:
        return f'Queries ran <span class="accent">{wait["speedup"]:.1f}× faster</span> with AtScale aggregates.'
    if stab and stab["passed"]:
        return (f'Query times stayed <span class="accent">stable</span> from {stab["base_users"]} '
                f'to {stab["top_users"]} users.')
    return 'AtScale <span class="accent">value</span> report.'


def lead_number(summary: dict) -> tuple[str, str]:
    ext, users = summary["extrapolation"], summary["headline_users"]
    if ext:
        return fmt_hours(ext["wait_hours_per_year"]), "less waiting for report users per year (estimate, see the calculation below)"
    wait = (summary["savings"].get(str(users)) or {}).get("wait") if users is not None else None
    if wait:
        return fmt_ms(wait["total_saved"]), f"less waiting across the {wait['matched']} test queries at {users} user{'s' if users != 1 else ''}"
    stab = summary["stability"]
    if stab and stab["ratio"]:
        return f"{stab['ratio']:.2f}×", f"P95 growth from {stab['base_users']} to {stab['top_users']} users with aggregates"
    return "n/a", "not enough runs to compare"


def fact_wait(summary: dict) -> list[str]:
    users = summary["headline_users"]
    if users is None:
        return ['<li>User wait time saved: not measured. It needs a <code>noaggs</code> and a <code>nocache</code> run at the same user count.</li>']
    s = summary["savings"][str(users)]
    w = s["wait"]
    faster = f', {w["speedup"]:.1f}× faster' if w["speedup"] else ""
    out = [f'<li>At {users} user{"s" if users != 1 else ""}, the {w["matched"]} test queries took {esc(fmt_ms(w["total_before"]))} '
           f'on the warehouse alone and {esc(fmt_ms(w["total_after"]))} with AtScale aggregates. '
           f'That is {esc(fmt_ms(w["total_saved"]))} less waiting{faster}.</li>']
    wh = s.get("warehouse")
    if wh and wh["total_before"]:
        cut = wh["total_saved"] / wh["total_before"]
        out.append(f'<li>The warehouse spent {esc(fmt_ms(wh["total_saved"]))} less time running these queries '
                   f'({esc(fmt_pct(cut))} less), because AtScale read small aggregate tables instead of the base tables.</li>')
    elif not wh:
        out.append('<li>Warehouse time saved: not measured. The runs have no AtScale diagnostics (query-diagnostics.jsonl).</li>')
    if w["slower_with_atscale"]:
        out.append(f'<li>{w["slower_with_atscale"]} of {w["matched"]} queries were slower with aggregates. '
                   'They count as negative savings in every total.</li>')
    return out


def fact_stability(summary: dict) -> list[str]:
    st = summary["stability"]
    if not st:
        return ['<li>Stability under load: not measured. It needs <code>nocache</code> runs at two or more user counts.</li>']
    verdict = "PASS" if st["passed"] else "FAIL"
    out = [f'<li><strong class="status">{verdict}</strong> With aggregates, P95 went from {esc(fmt_ms(st["base_p95"]))} at '
           f'{st["base_users"]} user{"s" if st["base_users"] != 1 else ""} to {esc(fmt_ms(st["top_p95"]))} at {st["top_users"]} users: {st["ratio"]:.2f}× '
           f'(goal: at most {st["max_ratio"]:g}×). The highest error rate was {st["worst_error_pct"]:.1f}% '
           f'(goal: at most {st["max_error_pct"]:g}%).</li>']
    if st["noaggs_ratio"]:
        a, b = st["noaggs_users"]
        out.append(f'<li>Without aggregates, P95 grew {st["noaggs_ratio"]:.1f}× from {a} to {b} users.</li>')
    return out


def fact_current(summary: dict) -> list[str]:
    s = summary["settings"]
    st = summary["stability"]
    if not s["current_p95_ms"] or not st:
        return []
    return [f'<li>{esc(s["current_label"])}: P95 {esc(fmt_ms(s["current_p95_ms"]))}. '
            f'With AtScale at {st["top_users"]} users: P95 {esc(fmt_ms(st["top_p95"]))}.</li>']


def fact_year(summary: dict) -> list[str]:
    ext = summary["extrapolation"]
    if not ext or "warehouse_hours_per_year" not in ext:
        return []
    text = f'Projected to a year, the warehouse saves about {esc(fmt_hours(ext["warehouse_hours_per_year"]))} of query time'
    if "warehouse_eur_per_year" in ext:
        text += f', or up to €{fmt_num(ext["warehouse_eur_per_year"])} at €{ext["eur_per_hour"]:g} per warehouse hour'
    return [f"<li>{text}.</li>"]


def method_html(summary: dict) -> str:
    users = summary["headline_users"]
    ext = summary["extrapolation"]
    lines = ['<p>Saved time per query = mean time on the warehouse alone (<code>--mode noaggs</code>) minus mean time '
             'with AtScale aggregates and no result cache (<code>--mode nocache</code>), for the same query at the same '
             'user count. User wait time is measured at the client. Warehouse time is AtScale\'s Outbound phase.</p>']
    if ext:
        lines.append(f'<p>Per year = {fmt_num(ext["queries_per_day"])} queries per day ({esc(ext["source"])}) × '
                     f'{ext["working_days"]:g} working days × {esc(fmt_ms(ext["mean_wait_saved_ms"]))} mean saving per query'
                     f'{" (at " + str(users) + " user)" if users == 1 else ""}. This assumes that real queries look like '
                     'the test queries.</p>')
    else:
        lines.append('<p>No yearly projection: set <code>VALUE_QUERIES_PER_DAY</code> in config/.env, or run '
                     '<code>python3 scripts/5-report/baseline-query-volume.py --days 30</code>.</p>')
    if ext and "warehouse_eur_per_year" in ext:
        lines.append('<p>The euro figure is an upper bound, not an invoice. Warehouse billing depends on uptime, '
                     'auto-suspend and concurrency, so a saved query second does not always save a billed second.</p>')
    return "".join(lines)


def executive_html(summary: dict) -> str:
    number, caption = lead_number(summary)
    t = summary["target"]
    target = " / ".join(esc(x) for x in (t.get("catalog"), t.get("model")) if x) or "model not recorded"
    facts = "".join(fact_wait(summary) + fact_stability(summary) + fact_current(summary) + fact_year(summary))
    chart = p95_chart(summary["runs"], Settings(**summary["settings"]))
    return f"""
<header class="top">{logo_html()}<p class="meta">Query set {esc(summary['query_set'])} · {target} · built {esc(summary['built_at'][:10])}</p></header>
<h1>{headline_html(summary)}</h1>
<section class="lead">
  <div class="big"><div class="num">{esc(number)}</div><p>{esc(caption)}</p></div>
  <ul class="facts">{facts}</ul>
</section>
<section>
  <h2>P95 query time as users grow</h2>
  <p class="sub">The 95th percentile: 95% of queries finished faster than this. A flat line means users wait the same time at 50 users as at 1.</p>
  {chart or '<p>Not measured.</p>'}
  <p class="legend">{legend_html(summary['runs'])}</p>
</section>
<section class="method"><h2>How the numbers are calculated</h2>{method_html(summary)}</section>
"""


def legend_html(table: list[dict]) -> str:
    kinds = {r["kind"] for r in table}
    items = [f'<span><i style="background:{c}"></i>{esc(n)}</span>' for k, (n, c) in SERIES.items() if k in kinds]
    return " ".join(items)


def logo_html() -> str:
    try:
        svg = LOGO_SVG.read_text(encoding="utf-8")
    except OSError:
        return '<strong class="wordmark">AtScale</strong>'
    svg = re.sub(r"<\?xml[^>]*\?>", "", svg).strip()
    return f'<div class="logo" aria-label="AtScale">{svg}</div>'


# ------------------------------------------------------------- appendix

KIND_NAMES = {vr.WARMUP_PREFIX: "First touch (warm-up, nocache)", "noaggs": "Warehouse only (noaggs)",
              "nocache": "Aggregates, no result cache (nocache)", "cache": "Aggregates and result cache (cache)"}


def _table(head: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{esc(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def runs_table(summary: dict) -> str:
    rows = [[esc(KIND_NAMES[r["kind"]]), str(r["users"]), fmt_num(r["samples"]),
             f'{r["error_pct"]:.1f}%' if r["error_pct"] is not None else "n/a",
             esc(fmt_ms(r["p50"])), esc(fmt_ms(r["p95"])), esc(fmt_pct(r["agg_rate"])),
             f'<code>{esc(Path(r["folder"]).name)}</code>'] for r in summary["runs"]]
    return _table(["Run", "Users", "Queries", "Errors", "P50", "P95", "Used an aggregate", "Folder"], rows)


def savings_table(summary: dict) -> str:
    rows = []
    for users, s in sorted(summary["savings"].items(), key=lambda kv: int(kv[0])):
        w, wh = s["wait"], s["warehouse"]
        rows.append([users, str(w["matched"]), esc(fmt_ms(w["total_before"])), esc(fmt_ms(w["total_after"])),
                     esc(fmt_ms(w["total_saved"])), f'{w["speedup"]:.1f}×' if w["speedup"] else "n/a",
                     esc(fmt_ms(wh["total_saved"])) if wh else "not measured"])
    if not rows:
        return "<p>Not measured.</p>"
    return _table(["Users", "Queries matched", "Warehouse only", "With aggregates", "Wait saved", "Faster",
                   "Warehouse time saved"], rows)


def first_touch_html(summary: dict) -> str:
    ft = summary["first_touch"]
    if not ft:
        return "<p>Not measured. Run a warm-up first: <code>loadtest run 1u --mode nocache --label warmup-nocache</code>.</p>"
    c, w = ft["cold"], ft["warm"]
    return (f"<p>In the first run, AtScale built aggregates while the queries arrived. Nobody tuned anything by hand. "
            f"P95 went from {esc(fmt_ms(c['p95']))} in the first run to {esc(fmt_ms(w['p95']))} once the aggregates existed. "
            f"The share of queries that used an aggregate went from {esc(fmt_pct(c['agg_rate']))} to {esc(fmt_pct(w['agg_rate']))}.</p>")


def top_table(summary: dict) -> str:
    rows = [[esc(q["name"]), esc(fmt_ms(q["before"])), esc(fmt_ms(q["after"])), esc(fmt_ms(q["saved"])),
             esc(fmt_ms(q["warehouse_saved"])) if q["warehouse_saved"] is not None else "n/a"]
            for q in summary["top_queries"]]
    if not rows:
        return "<p>Not measured.</p>"
    return _table(["Query", "Warehouse only", "With aggregates", "Wait saved", "Warehouse time saved"], rows)


def missing_html(summary: dict) -> str:
    items = [f'<li>{esc(KIND_NAMES[m["kind"]])}, {m["users"]} user{"s" if m["users"] != 1 else ""}: '
             f'<code>{esc(m["command"])}</code></li>' for m in summary["missing"]]
    skipped = [f"<li>Burst run left out (it measures arrival, not scale): <code>{esc(p)}</code></li>"
               for p in summary["skipped_burst_runs"]]
    if not items and not skipped:
        return "<p>Every run of the value suite is present.</p>"
    return f"<ul>{''.join(items + skipped)}</ul>"


def appendix_html(summary: dict) -> str:
    curve = summary["agg_curve"]
    curve_name = "the warm-up run" if curve["run"] == vr.WARMUP_PREFIX else "the 1-user nocache run"
    agg = (f'<p class="sub">Share of queries that used an aggregate, in {len(curve["slices"])} equal parts of {curve_name}, in time order.</p>{agg_chart(curve["slices"])}'
           if curve["slices"] else "<p>Not measured: the runs have no AtScale diagnostics.</p>")
    users = summary["headline_users"]
    return f"""
<section class="appendix">
<h2>Appendix: the numbers behind the summary</h2>
<h3>Runs used</h3>{runs_table(summary)}
<h3>Time saved per user count</h3>{savings_table(summary)}
<h3>First touch against warm</h3>{first_touch_html(summary)}
<h3>Aggregate use during the run</h3>{agg}
<h3>The {TOP_QUERIES} queries that saved the most{f' (at {users} user{"s" if users != 1 else ""})' if users else ''}</h3>{top_table(summary)}
<h3>Not measured</h3>{missing_html(summary)}
</section>
"""


CSS = f"""
*{{box-sizing:border-box}}
body{{margin:0;background:{WARM_WHITE};color:{INK};font:16px/1.5 Inter,"Helvetica Neue",Arial,sans-serif}}
main{{max-width:1040px;margin:0 auto;padding:48px 32px 96px}}
.top{{display:flex;justify-content:space-between;align-items:center;gap:24px;margin-bottom:48px}}
.logo svg{{height:28px;width:auto;display:block}}
.meta,.sub,.axis,code{{font-family:"JetBrains Mono",Menlo,Consolas,monospace}}
.meta{{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:{MUTED};margin:0}}
h1{{font-weight:800;font-size:56px;line-height:.95;letter-spacing:-.035em;margin:0 0 48px;max-width:900px}}
h2{{font-weight:800;font-size:32px;letter-spacing:-.03em;margin:64px 0 8px}}
h3{{font-weight:700;font-size:20px;margin:40px 0 8px}}
.accent{{color:{COBALT}}}
.lead{{display:grid;grid-template-columns:5fr 7fr;gap:48px;align-items:start;border-top:1px solid {INK};padding-top:32px}}
.big .num{{font-weight:800;font-size:88px;line-height:.85;letter-spacing:-.05em;color:{COBALT}}}
.big p{{margin:16px 0 0;font-size:18px}}
.facts{{margin:0;padding-left:20px}} .facts li{{margin-bottom:12px}}
.status{{font-family:"JetBrains Mono",Menlo,monospace;font-size:13px;letter-spacing:.06em;margin-right:6px}}
.sub{{font-size:13px;color:{MUTED};margin:0 0 16px}}
.chart{{width:100%;height:auto;display:block}} .chart.small{{max-width:560px}}
.grid{{stroke:{SNOW_GREY};stroke-width:1}} .current{{stroke:{INK};stroke-width:1.5;stroke-dasharray:6 4}}
.axis{{font-size:11px;fill:{MUTED}}} .label{{font-size:13px;fill:{INK}}}
.legend span{{margin-right:20px;font-size:14px}} .legend i{{display:inline-block;width:12px;height:12px;margin-right:6px;vertical-align:-1px}}
.method{{background:{SNOW_GREY};padding:8px 32px 24px;margin-top:64px}}
code{{font-size:.85em;background:{SNOW_GREY};padding:1px 4px}}
.method code{{background:{WARM_WHITE}}}
table{{border-collapse:collapse;width:100%;font-size:14px;margin:8px 0}}
th{{background:{SNOW_GREY};text-align:left;font-weight:700}} th,td{{padding:8px 10px;border-bottom:1px solid {SNOW_GREY};vertical-align:top}}
.appendix{{margin-top:96px;border-top:1px solid {INK}}}
@media print{{.appendix{{break-before:page}} main{{padding:0}}}}
@media (max-width:760px){{.lead{{grid-template-columns:1fr}} h1{{font-size:40px}}}}
"""


def render_page(summary: dict) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>AtScale value report: {esc(summary["query_set"])}</title><style>{CSS}</style></head>'
            f'<body><main>{executive_html(summary)}{appendix_html(summary)}</main></body></html>')


# ------------------------------------------------------------- main

def out_dir(archive_dir: Path, set_name: str) -> Path:
    base = archive_dir / f"value_{datetime.now().strftime('%Y%m%d-%H%M')}_{set_name}"
    path, n = base, 2
    while path.exists():
        path, n = base.with_name(f"{base.name}-{n}"), n + 1
    return path


def explicit_runs(folders: list[str]) -> list[vr.RunMeta]:
    metas = []
    for folder in folders:
        path = Path(folder)
        path = (path if path.is_absolute() else REPO_ROOT / path).resolve()
        meta = vr.read_meta(path)
        if not meta:
            raise SystemExit(f"{folder}: not an archived load stage run (no run-info.json with a loadtest-<N>u stage)")
        metas.append(meta)
    return metas


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("runs", nargs="*", help="run folders that win over the automatic pick")
    p.add_argument("--set", dest="query_set", default=None, help="query set (default QUERY_SET)")
    p.add_argument("--archive-dir", type=Path, default=ARCHIVE_DIR)
    p.add_argument("--out", type=Path, default=None, help="output folder (default results-archive/value_<time>_<set>/)")
    p.add_argument("--baseline", type=Path, default=BASELINE_JSON, help="baseline-query-volume.json for queries per day")
    p.add_argument("--queries-per-day", default=None)
    p.add_argument("--working-days", default=None)
    p.add_argument("--eur-per-hour", default=None, help="warehouse price per hour, for the euro figure")
    p.add_argument("--current-p95", default=None, help="P95 of the current solution, e.g. 12s")
    p.add_argument("--current-label", default=None, help="name of the current solution, e.g. 'SSAS today'")
    p.add_argument("--max-ratio", default=None, help="stability goal: P95 at most users / P95 at fewest users")
    p.add_argument("--max-error-pct", default=None, help="stability goal: highest error rate in percent")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    _env.load_env()
    set_name = args.query_set or os.environ.get("QUERY_SET", "")
    if not set_name:
        raise SystemExit("No query set: pass --set NAME or set QUERY_SET in config/.env")
    try:
        settings = load_settings(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    chosen, skipped = vr.select(vr.find_runs(args.archive_dir, set_name), explicit_runs(args.runs))
    summary = build_summary(chosen, skipped, settings, set_name)
    dest = args.out or out_dir(args.archive_dir, set_name)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "value-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (dest / "value-report.html").write_text(render_page(summary), encoding="utf-8")
    print(f"Value report: {vr_rel(dest / 'value-report.html')}")
    for m in summary["missing"]:
        print(f"  not measured: {m['kind']} {m['users']}u  ->  {m['command']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
