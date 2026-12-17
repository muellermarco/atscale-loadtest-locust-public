#!/usr/bin/env python3
"""Build a Postman v2.1 collection from a Locust stage plan, to run single queries by hand.

Purpose
    Every XMLA query of the plan (Q01..Qnn) becomes one Postman request that
    POSTs the same SOAP Execute envelope to {{XMLA_ENDPOINT}} with the same
    headers the load test sends (Content-Type text/xml; SOAPAction Execute).
    The plan's ${CatalogName}/${ModelName} placeholders become the collection
    variables {{CatalogName}}/{{ModelName}}; a multi-target plan's numbered
    ${CatalogName_N}/${ModelName_N} become {{CatalogName_N}}/{{ModelName_N}}
    with the plan's names as defaults. The cache and aggregate switches
    become {{QueryCacheFlag}}, {{UseAggregatesFlag}} and
    {{GenerateAggregatesFlag}} (default true). Each request has a test script
    that asserts HTTP 200 and no SOAP fault, and logs the AtScale queryId.
    SQL queries are left out: Postman sends HTTP only.

Inputs
    --set NAME   query set (default QUERY_SET in config/.env)
    --plan FILE  plan to read (default queries/3-ready/locust/<set>/loadtest-1u-allqueries.json)
    --out FILE   collection to write (default queries/3-ready/postman/<set>/<set>.postman_collection.json)
    --catalog-default/--model-default  one-target plans: variable defaults
                 (default: the names in the plan)

Run
    python3 scripts/3-generate/generate-postman.py --set Internet_Sales_20261209
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import _env  # noqa: E402
import _paths  # noqa: E402

DEFAULT_PLAN = "loadtest-1u-allqueries.json"
FLAG_NAMES = ("QueryCacheFlag", "UseAggregatesFlag", "GenerateAggregatesFlag")

TEST_SCRIPT = """\
pm.test("HTTP 200", () => pm.response.to.have.status(200));
const body = pm.response.text() || "";
pm.test("No SOAP Fault", () => {
    pm.expect(body).to.not.include("<soap:Fault");
    pm.expect(body).to.not.include(":Fault>");
});
const m = body.match(/queryId[^>]*>([^<]+)</);
if (m) {
    console.log(pm.info.requestName, "queryId:", m[1], "elapsed ms:", pm.response.responseTime);
    pm.collectionVariables.set("LastQueryId", m[1]);
}
"""


def _to_postman_vars(text: str) -> str:
    return re.sub(r"\$\{((?:CatalogName|ModelName)(?:_\d+)?|QueryCacheFlag|UseAggregatesFlag|GenerateAggregatesFlag)\}",
                  r"{{\1}}", text)


def _statement(body: str) -> str:
    m = re.search(r"<Statement>(.*?)</Statement>", body, flags=re.S)
    return m.group(1) if m else ""


def _target_vars(plan: dict, catalog_default: str | None, model_default: str | None) -> tuple[list[dict], str]:
    if plan.get("multi_target"):
        rows = []
        for t in plan["targets"]:
            rows.append({"key": f"CatalogName_{t['n']}", "value": t["catalog"], "type": "string",
                         "description": f"Target {t['n']}: catalog of the queries logged on {t['catalog']}/{t['model']}"})
            rows.append({"key": f"ModelName_{t['n']}", "value": t["model"], "type": "string",
                         "description": f"Target {t['n']}: model of the queries logged on {t['catalog']}/{t['model']}"})
        return rows, ("- CatalogName_N / ModelName_N: catalog and model of target N; the defaults are the "
                      "catalogs and models the queries were logged on\n")
    target = plan["targets"][0]
    return ([{"key": "CatalogName", "value": catalog_default or target["catalog"], "type": "string"},
             {"key": "ModelName", "value": model_default or target["model"], "type": "string"}],
            "- CatalogName: XMLA catalog name (e.g. AtScaleModels_main)\n- ModelName: model the queries run on\n")


def build(plan: dict, catalog_default: str | None, model_default: str | None, endpoint_default: str) -> dict:
    items_mdx, items_dax = [], []
    for q in plan["queries"]:
        if q["language"] == "SQL":
            continue
        name = f"Q{q['seq']:02d} {q['language']} {(q.get('source_id') or '')[:8] or q['filename']}"
        item = {
            "name": name,
            "event": [{"listen": "test", "script": {"type": "text/javascript", "exec": TEST_SCRIPT.splitlines()}}],
            "request": {
                "method": "POST",
                "header": [
                    {"key": "Content-Type", "value": "text/xml; charset=utf-8"},
                    {"key": "SOAPAction", "value": "urn:schemas-microsoft-com:xml-analysis:Execute"},
                ],
                "body": {"mode": "raw", "raw": _to_postman_vars(q["body"]).rstrip("\n"), "options": {"raw": {"language": "xml"}}},
                "url": {"raw": "{{XMLA_ENDPOINT}}", "host": ["{{XMLA_ENDPOINT}}"]},
                "description": f"{q['language']} query replayed from the AtScale load test plan.\n\nStatement:\n\n```\n{_statement(q['body'])[:4000]}\n```",
            },
            "response": [],
        }
        (items_dax if q["language"] == "DAX" else items_mdx).append(item)
    total = len(items_mdx) + len(items_dax)
    target_vars, vars_doc = _target_vars(plan, catalog_default, model_default)
    return {
        "info": {
            "_postman_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "atscale-locust-loadtest-postman")),
            "name": f"AtScale XMLA - {total} load-test queries",
            "description": (
                "All XMLA queries from the AtScale load test (MDX and DAX), one request each, "
                "posted as XMLA Execute SOAP envelopes.\n\n"
                "Set the collection variables before running:\n"
                "- XMLA_ENDPOINT: https://<host>/engine/xmla/<xmla-token>\n"
                + vars_doc +
                "- QueryCacheFlag, UseAggregatesFlag, GenerateAggregatesFlag: true or false\n\n"
                "Run the whole collection with the Collection Runner (or `newman run`) to send "
                "all queries one after the other; each request asserts HTTP 200 and no SOAP fault and "
                "logs the AtScale queryId to the console."
            ),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "item": [
            {"name": f"MDX ({len(items_mdx)})", "item": items_mdx},
            {"name": f"DAX ({len(items_dax)})", "item": items_dax},
        ],
        "variable": [
            {"key": "XMLA_ENDPOINT", "value": endpoint_default, "type": "string"},
            *target_vars,
            *({"key": f, "value": "true", "type": "string"} for f in FLAG_NAMES),
            {"key": "LastQueryId", "value": "", "type": "string"},
        ],
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--set", dest="query_set", default=None)
    p.add_argument("--plan", type=Path, default=None)
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--catalog-default", default=None)
    p.add_argument("--model-default", default=None)
    p.add_argument("--endpoint-default", default="https://<host>/engine/xmla/<token>")
    a = p.parse_args()

    _env.load_env()
    qs = _paths.query_set(a.query_set)
    plan_path = a.plan or qs.plans / DEFAULT_PLAN
    if not plan_path.is_file():
        raise SystemExit(f"No plan at {plan_path}. Run loadtest prepare (or generate-plans.py --set {qs.name} --all-stages) first, or pass --plan.")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    col = build(plan, a.catalog_default, a.model_default, a.endpoint_default)
    out = a.out or qs.postman / f"{qs.name}.postman_collection.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(col, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{sum(len(f['item']) for f in col['item'])} requests -> {out}")
    n_sql = sum(1 for q in plan["queries"] if q["language"] == "SQL")
    if n_sql:
        print(f"Skipped {n_sql} SQL quer{'y' if n_sql == 1 else 'ies'}: Postman sends HTTP only. "
              "Run SQL queries with a PostgreSQL client on SQL_ENDPOINT.")


if __name__ == "__main__":
    main()
