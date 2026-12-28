# Example files for each pipeline step

These files show what each step of the pipeline reads and writes. They use
four queries (2 MDX, 2 DAX) over AtScale's public Internet Sales sample
model (`internet_sales`). They hold no customer data.

The steps match "Steps to run a test" in the main `README.md`. The real
working folders (`queries/1-extracted/<set>/`, `queries/2-converted/<set>/`,
`queries/3-ready/locust/<set>/`, `results/`, `results-archive/`) are
gitignored. The examples have no set level: each folder holds one example.

| Folder | Step | Made by | What it shows |
|---|---|---|---|
| `1-extracted/` | Input to step 0 | Hand-written | The delivered query export, as JSON and as CSV, with the fields from "Input data" |
| `2-converted/` | Output of step 0 | `convert-queries.py from-json` | One XMLA `Execute` envelope and one `.meta.json` per query |
| `3-ready/locust/` | Output of step 1 | `generate-plans.py` | The 10-user Locust plan and the query manifest |
| `3-ready/postman/` | Optional | `generate-postman.py` | The Postman collection built from the 10-user plan |
| `4-results-synthetic/` | Output of steps 2 to 5 | `process-results.py` on a synthetic `results.csv` | The report files and `run-info.json` of one archived run |
| `5-value-synthetic/` | Value report | `build-value-report.py` on runs from `tests/value_fixture.py` | The value report (`value-report.html`, `value-summary.json`) and the seven archived runs it compares |
| `multi-target/` | Steps 0, 1 and Postman | The same scripts | A set with two catalogs and two models: the export with `catalogName`, the 10-user plan with `CatalogName_1`/`ModelName_1` and `CatalogName_2`/`ModelName_2`, the manifest and the Postman collection |

## Limits of the examples

- The MDX and DAX names come from the Internet Sales model metadata. They
  were not replayed over XMLA. Check them with
  `scripts/1-setup/discover-target.py` before you run them against an
  instance.
- The ids and GUIDs in `1-extracted/` are placeholders. The converter
  names files after the first 8 characters of `id`, so keep those unique.
- `4-results-synthetic/` comes from generated timings, not from a real
  Locust run. It has no Locust HTML report and no AtScale diagnostics, so
  the phase breakdown shows `n/a` and the executive summary shows the SLA
  as not met (diagnostics coverage is 0 %). Use it to see the file layout,
  not as a performance figure.
- `5-value-synthetic/` also comes from generated timings and diagnostics
  (eight made-up queries). Its savings, hours and euro figures show the
  layout of the value report. They are not results.

## Reproduce the examples

Run these commands from the repository root:

```bash
python3 scripts/2-convert/convert-queries.py from-json examples/1-extracted/example-queries.json --set example --replace --source example --xmla-catalog SET_CATALOG_NAME
python3 scripts/3-generate/generate-plans.py --set example --users 10 --stage-id loadtest-10u --think-time 0.75 --catalog-default SET_CATALOG_NAME --model-default SET_MODEL_NAME --out "$PWD/examples/3-ready/locust/loadtest-10u-allqueries.json"
python3 scripts/3-generate/generate-postman.py --set example --plan examples/3-ready/locust/loadtest-10u-allqueries.json --out examples/3-ready/postman/atscale-xmla-queries.postman_collection.json
```

For the multi-target example:

```bash
python3 scripts/2-convert/convert-queries.py from-json examples/multi-target/1-extracted/example-queries.json --set example-multi --replace --source example
python3 scripts/3-generate/generate-plans.py --set example-multi --users 10 --stage-id loadtest-10u --think-time 0.75 --out "$PWD/examples/multi-target/3-ready/locust/loadtest-10u-allqueries.json"
python3 scripts/3-generate/generate-postman.py --set example-multi --plan examples/multi-target/3-ready/locust/loadtest-10u-allqueries.json --out examples/multi-target/3-ready/postman/atscale-xmla-queries.postman_collection.json
```

For the value report example:

```bash
python3 tests/value_fixture.py examples/5-value-synthetic/runs
python3 scripts/5-report/build-value-report.py --set synthetic_set --archive-dir examples/5-value-synthetic/runs --out examples/5-value-synthetic --queries-per-day 4000 --eur-per-hour 8 --current-p95 14s --current-label "SSAS today" --baseline /nonexistent
```

The multi-target set needs no `--xmla-catalog`: each record carries its `catalogName`. The TPC-DS query is synthetic and was not replayed.

The commands use a query set called `example`. `convert-queries.py` writes
the envelopes to `queries/2-converted/example/`, and `generate-plans.py`
writes the manifest to `queries/3-ready/locust/example/query-manifest.csv`.
The timestamps in the `2-converted/` file names change on every run; they
show up in the `filename` field of the plans.
