#!/usr/bin/env python3
"""Build the Locust test plans of one query set from queries/2-converted/<set>/.

Purpose
    Write one plan per stage: a JSON file that scripts/4-run/locustfile.py
    runs. A plan holds the stage shape (users, ramp-up, pause, cycles) and
    every query of the set in one fixed order, with the request body written
    into the plan. All plans of one call share that order, so Q01..Qnn mean
    the same query across the 1u/10u/.../burst results.

Inputs
    --set NAME            query set (default QUERY_SET in config/.env)
    --all-stages          one plan per row of --stages-csv that has a plan_file
                          (what `loadtest prepare` calls)
    --stages-csv FILE     stage rows (default scripts/defaults/stages-loadtest-allqueries.csv)
    --users/--stage-id/--ramp-up/--think-time/--cycles/--out
                          one plan with that shape, instead of --all-stages
    --catalog-default/--model-default/--label-default
                          defaults for a one-target set (else config/.env)

Outputs
    queries/3-ready/locust/<set>/<plan_file>.json and query-manifest.csv.

How the requests are written
    XMLA (MDX and DAX): the converted SOAP envelope, with the catalog and the
    model replaced by ${CatalogName} and ${ModelName} (MDX FROM [..], DAX
    <Cube>), and three cache and aggregate properties after <Catalog>:
    <UseQueryCache>/<UseAggregateCache> from ${QueryCacheFlag},
    <UseAggregates> from ${UseAggregatesFlag}, <GenerateAggregates> from
    ${GenerateAggregatesFlag}. The locustfile fills the variables at start:
    the flags from the run mode (cache, nocache, noaggs), the names from
    config/.env or --var.
    SQL: the statement with the quoted catalog (schema) and model (table)
    names replaced the same way. The locustfile sends `set use_local_cache`
    and `set create_aggregates` once on each user's connection.
    A set with several targets (catalog and model pairs) numbers them:
    ${CatalogName_1}/${ModelName_1}, ${CatalogName_2}/..., in sorted
    (catalog, model) order. Each query keeps the target it was logged under.

Run
    python3 scripts/3-generate/generate-plans.py --set Internet_Sales_20261209 --all-stages

Idempotent: it rewrites query-manifest.csv and the plans from scratch. Do not
edit a plan by hand; the next run overwrites it.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import _env  # noqa: E402
import _paths  # noqa: E402

REPO_ROOT = _env.REPO_ROOT
PLAN_FORMAT = "atscale-locust-plan/1"
LOADTEST_STAGES_CSV = REPO_ROOT / "scripts" / "defaults" / "stages-loadtest-allqueries.csv"
DEFAULT_PLAN_NAME = "loadtest-100u-allqueries.json"
REQUEST_SUFFIXES = (".xml", ".sql")

# (variable, XMLA properties it drives, what it means)
FLAGS = (
    ("QueryCacheFlag", ("UseQueryCache", "UseAggregateCache"),
     "XMLA UseQueryCache and UseAggregateCache, SQL set use_local_cache. false = no result from the query cache or aggregate cache"),
    ("UseAggregatesFlag", ("UseAggregates",),
     "XMLA UseAggregates (no SQL equivalent). false = every XMLA query goes to the warehouse tables"),
    ("GenerateAggregatesFlag", ("GenerateAggregates",),
     "XMLA GenerateAggregates, SQL set create_aggregates. false = this run does not make AtScale build new aggregates"),
)
# (variable, SQL session setting) for SQL queries.
SQL_SETTINGS = (("QueryCacheFlag", "use_local_cache"), ("GenerateAggregatesFlag", "create_aggregates"))
CATALOG_ELEMENT = re.compile(r"^([ \t]*)(<Catalog>[^<]*</Catalog>)(\r?\n)?", re.M)


# ------------------------------------------------------------- converted queries

def _request_files(converted_dir: Path) -> list[Path]:
    """Converted requests in file-name order: XMLA envelopes and SQL statements together."""
    return sorted((f for suffix in REQUEST_SUFFIXES for f in converted_dir.glob(f"*{suffix}")), key=lambda f: f.name)


def _meta_for(request_file: Path) -> dict:
    meta_file = request_file.with_suffix("").with_suffix(".meta.json")
    return json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}


def load_converted(converted_dir: Path) -> list[dict]:
    """Every converted request of the set: XMLA envelopes (.xml) and SQL statements (.sql)."""
    rows = []
    for request_file in _request_files(converted_dir):
        meta = _meta_for(request_file)
        body = request_file.read_text(encoding="utf-8")
        if request_file.suffix == ".sql":
            language = "SQL"
        else:
            language = (meta.get("language") or ("DAX" if "<Cube>" in body else "MDX")).upper()
        rows.append({
            "filename": request_file.name,
            "body": body,
            "language": language,
            "weight": int(meta.get("weight", 1)),
            "catalog": meta.get("xmla_catalog", ""),
            "model": meta.get("model", ""),
            "source_model": meta.get("source_model") or meta.get("model", ""),
            "source_client": meta.get("source_client", ""),
            "source_id": meta.get("source_id", ""),
        })
    return rows


def targets_of(rows: list[dict]) -> list[tuple[str, str]]:
    """Distinct (catalog, model) pairs, sorted: target 1 is the first pair."""
    return sorted({(r.get("catalog", ""), r.get("model", "")) for r in rows})


def write_manifest(rows: list[dict], manifest_csv: Path, tagged: bool = False) -> None:
    manifest_csv.parent.mkdir(parents=True, exist_ok=True)
    fields = ["filename", "weight", "model", "source_client"] + (["catalog"] if tagged else [])
    with manifest_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} converted quer{'y' if len(rows) == 1 else 'ies'} -> {manifest_csv}")


def load_stages(stages_csv: Path) -> list[dict]:
    with stages_csv.open(newline="", encoding="utf-8") as f:
        return sorted(csv.DictReader(f), key=lambda s: int(s["order"]))


# ------------------------------------------------------------- request bodies

def _vars(suffix: str) -> tuple[str, str]:
    return f"${{CatalogName{suffix}}}", f"${{ModelName{suffix}}}"


def inline_envelope(xml_text: str, model: str, suffix: str = "") -> str:
    """Catalog -> ${CatalogName}, DAX Cube -> ${ModelName}, MDX FROM [model] ->
    FROM [${ModelName}]. Everything else stays as converted. suffix "_2"
    uses target 2's variables. The locustfile XML-escapes the values."""
    catalog_var, model_var = _vars(suffix)
    text = re.sub(r"<Catalog>[^<]*</Catalog>", lambda _m: f"<Catalog>{catalog_var}</Catalog>", xml_text)
    text = re.sub(r"<Cube>[^<]*</Cube>", lambda _m: f"<Cube>{model_var}</Cube>", text)
    if model:
        text = re.sub(rf"FROM\s*\[{re.escape(model)}\]", lambda _m: f"FROM [{model_var}]", text, flags=re.I)
    return text


def add_flag_properties(xml_text: str) -> str:
    """The cache and aggregate properties, on new lines after <Catalog>, with its indent."""
    if "<UseQueryCache>" in xml_text:
        return xml_text

    def _insert(m: re.Match) -> str:
        indent, eol = m.group(1), m.group(3) or "\n"
        props = "".join(f"{indent}<{prop}>${{{name}}}</{prop}>{eol}" for name, props_, _d in FLAGS for prop in props_)
        return f"{indent}{m.group(2)}{eol}{props}"

    text, count = CATALOG_ELEMENT.subn(_insert, xml_text, count=1)
    if count == 0:
        raise ValueError("no <Catalog> property in the envelope")
    return text


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def inline_sql(sql_text: str, model: str, catalog: str, suffix: str = "") -> str:
    """SQL with the quoted catalog (schema) and model (table) names replaced by
    "${CatalogName}" and "${ModelName}". The locustfile doubles any double
    quote in the values."""
    catalog_var, model_var = _vars(suffix)
    text = sql_text
    for name, var in ((model, model_var), (catalog, catalog_var)):
        if name:
            text = text.replace(_quoted(name), f'"{var}"')
    return text


# ------------------------------------------------------------- plans

def think_label(think_min: float, think_max: float) -> str:
    """Pacing text in the thread-group name; build-report.py reads it back from results.csv."""
    if think_max <= 0:
        return "no think time"
    if think_min == think_max:
        return f"think {think_min:g}s"
    return f"think {think_min:g}-{think_max:g}s"


def plan_queries(queries: list[dict], targets: list[tuple[str, str]]) -> list[dict]:
    multi = len(targets) > 1
    number = {t: i for i, t in enumerate(targets, 1)}
    out = []
    for i, q in enumerate(queries, 1):
        n = number[(q["catalog"], q["model"])] if multi else 1
        sfx = f"_{n}" if multi else ""
        if q["language"] == "SQL":
            body = inline_sql(q["body"], q["model"], q["catalog"], sfx)
        else:
            try:
                body = add_flag_properties(inline_envelope(q["body"], q["model"], sfx))
            except ValueError as exc:
                raise SystemExit(f"{q['filename']}: {exc}") from exc
        out.append({"seq": i, "language": q["language"], "source_id": q["source_id"], "filename": q["filename"],
                    "target": n, "body": body})
    return out


def build_plan(queries: list[dict], *, query_set: str, stage_id: str, users: int, ramp_up_sec: float,
               think: tuple[float, float], cycles: int, defaults: dict) -> dict:
    """One stage plan. defaults: label, and catalog/model for a one-target set."""
    if users < 1:
        raise SystemExit("users must be 1 or more")
    if cycles < 0:
        raise SystemExit("cycles must be 0 (repeat until --duration ends) or more")
    think_min, think_max = think
    targets = targets_of(queries)
    multi = len(targets) > 1
    ramp_label = "ramp-up 1s/user" if ramp_up_sec == users else f"ramp-up {ramp_up_sec:g}s"
    cycles_text = "repeated" if cycles == 0 else f"{cycles}"
    group = (f"{stage_id} - {users} users x {len(queries)} queries inline x {cycles_text} cycles, "
             f"{think_label(think_min, think_max)}, {ramp_label}")
    if multi:
        target_rows = [{"n": i, "catalog": c, "model": m} for i, (c, m) in enumerate(targets, 1)]
    else:
        target_rows = [{"n": 1, "catalog": defaults["catalog"], "model": defaults["model"]}]
    return {
        "format": PLAN_FORMAT,
        "generated_by": "scripts/3-generate/generate-plans.py (do not edit by hand)",
        "query_set": query_set,
        "stage_id": stage_id,
        "thread_group": group,
        "users": users,
        "ramp_up_sec": ramp_up_sec,
        "cycles": cycles,
        "think_min_sec": think_min,
        "think_max_sec": think_max,
        "label": defaults["label"],
        "multi_target": multi,
        "targets": target_rows,
        "flags": {name: {"default": "true", "meaning": desc} for name, _p, desc in FLAGS},
        "sql_settings": [{"flag": f, "setting": s} for f, s in SQL_SETTINGS],
        "queries": plan_queries(queries, targets),
    }


def write_plan(plan: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def plan_summary(plan: dict) -> str:
    return (f"{plan['users']} users x {len(plan['queries'])} queries, ramp-up {plan['ramp_up_sec']:g}s, "
            f"{think_label(plan['think_min_sec'], plan['think_max_sec'])}")


def generate_all_stages(queries: list[dict], qs: _paths.QuerySet, stages_csv: Path, defaults: dict) -> None:
    stages = [s for s in load_stages(stages_csv) if (s.get("plan_file") or "").strip()]
    if not stages:
        sys.exit(f"No row with a plan_file in {stages_csv}")
    for stage in stages:
        plan_file = stage["plan_file"].strip()
        if Path(plan_file).name != plan_file or not plan_file.endswith(".json"):
            sys.exit(f"{stages_csv}: plan_file {plan_file!r} must be a bare .json file name")
        plan = build_plan(queries, query_set=qs.name, stage_id=stage["stage"], users=int(stage["users_max"]),
                          ramp_up_sec=float(stage["ramp_up_sec"]),
                          think=(float(stage["think_min_sec"]), float(stage["think_max_sec"])), cycles=1, defaults=defaults)
        write_plan(plan, qs.plans / plan_file)
        print(f"{stage['stage']}: {plan_summary(plan)} -> {(qs.plans / plan_file).relative_to(REPO_ROOT)}")
    print(f"Set {qs.name}: {len(stages)} plan(s), {_defaults_desc(queries, defaults)}")


def _defaults_desc(queries: list[dict], defaults: dict) -> str:
    targets = targets_of(queries)
    if len(targets) > 1:
        return f"{len(targets)} targets: " + ", ".join(f"CatalogName_{i}={c} ModelName_{i}={m}" for i, (c, m) in enumerate(targets, 1))
    return f"CatalogName={defaults['catalog']} ModelName={defaults['model']}"


def parse_think_time(value: str) -> tuple[float, float]:
    """'3,8' -> (3.0, 8.0); '0' -> (0.0, 0.0) = no think time."""
    parts = [p.strip() for p in value.split(",") if p.strip()]
    try:
        lo, hi = (float(parts[0]),) * 2 if len(parts) == 1 else (float(parts[0]), float(parts[1]))
    except (ValueError, IndexError):
        raise SystemExit(f"--think-time expects MIN,MAX seconds or one number, got {value!r}") from None
    if len(parts) > 2 or lo < 0 or hi < 0 or lo > hi:
        raise SystemExit(f"--think-time: need 0 <= MIN <= MAX, got {value!r}")
    return lo, hi


def one_target_defaults(queries: list[dict], catalog: str | None, model: str | None) -> tuple[str, str]:
    """Catalog and model of a one-target set: the options, else config/.env, else the converted queries."""
    targets = targets_of(queries)
    set_catalog = targets[0][0] if targets else ""
    catalog_default = catalog or _env.os.environ.get("ATSCALE_SCHEMA", "") or set_catalog
    model_default = (model or _env.single_model(_env.os.environ.get("ATSCALE_TABLE", ""))
                     or next((q["source_model"] for q in queries if q["source_model"]), ""))
    if not catalog_default or not model_default:
        sys.exit("A one-target set needs --catalog-default/--model-default (or ATSCALE_SCHEMA/ATSCALE_TABLE in config/.env)")
    return catalog_default, model_default


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set", dest="query_set", default=None, help="query set (default QUERY_SET in config/.env)")
    parser.add_argument("--all-stages", action="store_true", help="one plan per --stages-csv row that has a plan_file")
    parser.add_argument("--stages-csv", type=Path, default=None, help="stage rows (default scripts/defaults/stages-loadtest-allqueries.csv)")
    parser.add_argument("--users", type=int, default=100, help="[one plan] concurrent users (default 100)")
    parser.add_argument("--stage-id", default="loadtest", help="[one plan] stage id; build-report.py groups results by it")
    parser.add_argument("--ramp-up", type=float, default=None, help="[one plan] seconds to start all users (default: 1 per user)")
    parser.add_argument("--think-time", default="0.75", metavar="MIN,MAX", help="[one plan] pause before each query in seconds (default 0.75; 3,8 = uniform random)")
    parser.add_argument("--cycles", type=int, default=1, help="[one plan] how often each user runs the whole query sequence; 0 = until the run's --duration ends")
    parser.add_argument("--out", type=Path, default=None, help=f"[one plan] output file (default queries/3-ready/locust/<set>/{DEFAULT_PLAN_NAME})")
    parser.add_argument("--catalog-default", default=None, help="one-target set: catalog name (default ATSCALE_SCHEMA)")
    parser.add_argument("--model-default", default=None, help="one-target set: model name (default ATSCALE_TABLE)")
    parser.add_argument("--label-default", default="InteractiveRun", help="free-text run label in every sample label")
    args = parser.parse_args()

    _env.load_env()
    qs = _paths.query_set(args.query_set)
    queries = load_converted(qs.converted)
    if not queries:
        sys.exit(f"No converted queries in {qs.converted}. Run scripts/2-convert/convert-queries.py --set {qs.name} first.")
    targets = targets_of(queries)
    write_manifest(queries, qs.plans / "query-manifest.csv", tagged=len(targets) > 1)
    if len(targets) > 1:
        if args.catalog_default or args.model_default:
            print("NOTE: the set has several targets: --catalog-default/--model-default are ignored.", file=sys.stderr)
        catalog_default = model_default = ""
    else:
        catalog_default, model_default = one_target_defaults(queries, args.catalog_default, args.model_default)
    defaults = {"catalog": catalog_default, "model": model_default, "label": args.label_default}

    if args.all_stages:
        generate_all_stages(queries, qs, args.stages_csv or LOADTEST_STAGES_CSV, defaults)
        return
    out = args.out or qs.plans / DEFAULT_PLAN_NAME
    if out.parent == Path("."):
        out = qs.plans / out
    plan = build_plan(queries, query_set=qs.name, stage_id=args.stage_id, users=args.users,
                      ramp_up_sec=args.ramp_up if args.ramp_up is not None else float(args.users),
                      think=parse_think_time(args.think_time), cycles=args.cycles, defaults=defaults)
    write_plan(plan, out)
    print(f"{args.stage_id}: {plan_summary(plan)} -> {out}")


if __name__ == "__main__":
    main()
