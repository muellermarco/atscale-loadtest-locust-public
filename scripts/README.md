# scripts/: one folder per workflow step

The folders are numbered in the order a run happens. Run everything from the
repository root; every script finds `config/.env` and the repository folders
itself. The Python scripts run on macOS, Linux and Windows (`python3` on
macOS and Linux, `python` on Windows). Only the run step needs Locust; it
runs with the Python of `.venv` (`loadtest setup` creates it).

| Step | Folder | Scripts | When |
|---|---|---|---|
| Setup | `1-setup/` | `discover-target.py` lists the catalog and model names and ids for `config/.env`. `export-queries.py` exports a new query set (inbound MDX, DAX and SQL; `--language` picks) of one or more models (`--model a/m1,m2`) to `queries/1-extracted/<set>/`, with each record's catalog and model name from `GET /v1/catalogs`. `windows/*.ps1` are one-off XMLA discovery and DAX envelope probes from debugging SOAP faults. | Once per target instance |
| Convert | `2-convert/` | `convert-queries.py` turns a query export (CSV or JSON) into replayable requests under `queries/2-converted/<set>/`: XMLA envelopes (`.xml`) for MDX and DAX, statement files (`.sql`) for SQL. A set with several catalogs keeps each query's own catalog. | When the query set changes |
| Generate | `3-generate/` | `generate-plans.py` builds the Locust plans of a set (one `.json` per stage) from `queries/2-converted/<set>/` into `queries/3-ready/locust/<set>/` (`--all-stages` = every stage in one call; a set with several targets gets `CatalogName_N`/`ModelName_N` per target). `generate-postman.py` builds the set's Postman collection from a plan. | When the query set or the stages change |
| Run | `4-run/` | `run-test.py` runs one plan with Locust (`locustfile.py`), merges the samples into `results/results.csv` and then calls step 5. `--ui` opens the Locust web UI, `--processes N` uses more CPU cores, `--duration` repeats the queries for a soak test. | Every run; this is the one command |
| Report | `5-report/` | `process-results.py` = diagnose, report and archive in one go (called by `run-test.py`, can be run again by hand). `fetch-query-diagnostics.py` and `build-report.py` are the two halves it calls. `baseline-query-volume.py` is a separate usage check. `build-value-report.py` compares the archived runs of a set (noaggs, nocache, cache, warm-up) and writes the value report. | After every run; by hand to rebuild a report or to add diagnostics later |
| Test | `../tests/` | `python3 -m unittest discover -s tests` checks the `loadtest` modules, multi-target sets (mock API, no AtScale instance), that a one-target set still gives the committed example plan, and real Locust runs against a local mock XMLA and SQL endpoint (`test_locust_run.py`, skipped without `.venv`). | After a change to the scripts |
| All steps | `loadtest.py` | The `loadtest` command (`loadtest.bat` / `loadtest.sh` in the repository root): `init`, `setup`, `check`, `export`, `sets`, `use`, `merge`, `prepare`, `smoke`, `run`, `report`, `suite value`, `value`, `share`, `status`. It calls the scripts of the numbered folders; its own code is `lib/lt_*.py`, `lib/goals.py` (result goals) and `lib/lt_venv.py` (the Locust environment). | The customer path, see README "Quick start" |
| Shared | `lib/` | `_env.py`, the `.env` loader and auth header helper every Python script imports; `_paths.py`, the query-set folders (`--set`, else `QUERY_SET` in `config/.env`); `pgwire.py`, the PostgreSQL wire protocol client of the SQL users and of the `check` probe. `value_runs.py`, the run selection and numbers of the value report. | Not run directly |

The usual run, after `loadtest prepare`:

```bash
.venv/bin/python scripts/4-run/run-test.py queries/3-ready/locust/<set>/loadtest-100u-allqueries.json
```

On Windows: `.venv\Scripts\python scripts\4-run\run-test.py queries\3-ready\locust\<set>\loadtest-100u-allqueries.json`.
`loadtest run 100u` does the same with a preflight check first. The finished
run, reports included, goes to `results-archive/<timestamp>_<set>_<plan>_<mode>/`.
