<p align="right">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/AtScale_Logo_RGB_KO.png">
    <img src="docs/img/AtScale_Logo_RGB_2C.png" alt="AtScale" width="140">
  </picture>
</p>

# AtScale load test with Locust

Load test your AtScale semantic layer with the MDX, DAX and SQL queries your users really send. The scripts take the queries from the AtScale query log, replay them with 1 to 100 concurrent users through [Locust](https://locust.io/) (MDX and DAX on the XMLA endpoint, SQL on the PostgreSQL wire protocol endpoint), and join the client timings with AtScale's own per-query breakdown in one report. You see at which user count response times go up, and whether the AtScale engine or the data warehouse causes it.

This repository is the Locust version of [atscale-xmla-jmeter-loadtest-public](https://github.com/muellermarco/atscale-xmla-jmeter-loadtest-public). The workflow, the `loadtest` commands, `config/.env` and the reports are the same; only the load generator differs (see [Differences from the JMeter version](#differences-from-the-jmeter-version)).

AtScale provides this repository as sample code, as is, without warranty or support. Read the [disclaimer](#disclaimer) before you use it.

## Contents

- [Quick start](#quick-start)
- [How the test works](#how-the-test-works)
- [Differences from the JMeter version](#differences-from-the-jmeter-version)
- [Requirements](#requirements)
- [Make your own copy](#make-your-own-copy)
- [Install](#install)
- [Configure the connection](#configure-the-connection)
- [Export the queries](#export-the-queries)
- [Test several models in one run](#test-several-models-in-one-run)
- [Run a test](#run-a-test)
- [Read the results](#read-the-results)
- [Show the value of AtScale](#show-the-value-of-atscale)
- [Query file format](#query-file-format)
- [Run single queries in Postman](#run-single-queries-in-postman)
- [Run from Airflow](#run-from-airflow)
- [Reference: plans, pacing and diagnostics](#reference-plans-pacing-and-diagnostics)
- [Repository layout](#repository-layout)
- [Disclaimer](#disclaimer)

## Quick start

This path is for the person who runs the test, on Windows, macOS or Linux. It needs Python 3.10 or later and, the first time, internet access to install Locust (see [Install](#install)). The `loadtest` command calls the numbered scripts that the rest of this README describes; they still work on their own.

On Windows, type `loadtest.bat`. On macOS and Linux, type `./loadtest.sh`. The steps below write `loadtest`.

1. Download the repository as a ZIP file (button `Code`, then `Download ZIP`) and unzip it.

   Keep the folder private: it will hold query text from your models. To get updates through git, see [Make your own copy](#make-your-own-copy).
2. Open a terminal in the folder. On Windows, type `cmd` in the address bar of File Explorer.
3. Run `loadtest init` and answer the questions.

   Result: `config/.env` with your host, tokens, models, stages and result goals. The secrets show only masked.
4. Run `loadtest setup`.

   Result: Locust and its packages in `.venv/`, as pinned in `requirements.txt`.
5. Run `loadtest check`.

   Result: every line says PASS. If a line says FAIL, do the fix in the line under it and run the check again.
6. Run `loadtest export`.

   Result: a new query set and the file `queries/1-extracted/<set>/review.csv`.
7. Open `review.csv` in Excel. Set `keep` to `no` for queries that are not real user traffic, then save the file as CSV.

   The export already marks queries from the AtScale MCP server, `LIMIT 1` probes and single executions as `no`. The `reason` column says why.
8. Run `loadtest prepare`.

   Result: one Locust plan per stage in `LOADTEST_USERS`.
9. Run `loadtest smoke`.

   Result: 1 user sends every query once, and the report opens with the goals verdict.
10. Run `loadtest run` to list the stages, then run one stage, for example `loadtest run 10u`.
11. Run `loadtest share` and send the ZIP file from `share/` to your AtScale contact.

`loadtest status` shows where you are and the next command. Every command has `--help`.

`loadtest.bat` and `loadtest.sh` use Python 3.10 or later from `PATH` (on Windows also `py -3`). `loadtest.bat` is not yet tested on a Windows machine.

### Commands

| Command | What it does |
|---|---|
| `loadtest init` | Asks for the host, the API token, the XMLA URL and the optional SQL and query text credentials. Lists the catalogs and models that the token can see; you pick them by number. Writes `config/.env` after a masked preview |
| `loadtest setup` | Creates `.venv/` and installs the pinned packages of `requirements.txt` (Locust 2.48.0). Installs from `vendor/wheels/` without internet when that folder has wheel files. `check`, `smoke` and `run` do this by themselves when `.venv/` is missing; `--force` installs again |
| `loadtest check` | Checks Python, Locust in `.venv/`, `config/.env`, the API token, the query text access, the catalog and model names, and sends one probe query per model on XMLA and SQL, with a 60 s timeout. `smoke` and `run` call it first; `--skip-check` turns that off |
| `loadtest export` | Exports the query log into a new query set (name: date and time, or `--name`) and writes `review.csv`. Options: `--days`, `--start`, `--end`, `--models`, `--user`; more options of `export-queries.py` after `--` |
| `loadtest sets` | Lists the query sets with export date, query window, queries, targets, prepared stages and runs |
| `loadtest use <set>` | Makes a set the current one (`QUERY_SET` in `config/.env`). Every command also takes `--set <set>` for one call |
| `loadtest merge <set> <set> ...` | Combines sets into a new one: the same statement is counted once, with the executions added up. The review decisions carry over |
| `loadtest prepare` | Converts the queries with `keep=yes` and creates one plan per stage. `--users 1,50` overrides `LOADTEST_USERS` once |
| `loadtest smoke` | Runs the 1-user stage |
| `loadtest run <stage>` | Runs one stage, then fetches the diagnostics, builds the report and archives the run. Without a stage, it lists the stages. Options: `--mode`, `--timeout`, `--ui`, `--processes`, `--duration`, `--var`, `--label` (see [Run options](#run-options)) |
| `loadtest suite value` | Runs the stages of the value report in a fixed order, then builds the report. Asks once before it starts. `--with-cache` adds 50 users with the result cache. See [Show the value of AtScale](#show-the-value-of-atscale) |
| `loadtest value [<run folder> ...]` | Builds the value report from the archived runs of the current set. Run folders you name replace the automatic pick |
| `loadtest report [<run folder>]` | Builds the report of an archived run again, for example after a change of `LOADTEST_GOALS` |
| `loadtest share` | Writes a ZIP file to `share/` with the reports and the timings of the current set's runs. `--all` takes every set, `--anonymize` replaces catalog and model names |
| `loadtest status` | Shows the current set, what is done and the next command |

### Stages, goals and timeouts

These keys in `config/.env` control the test. `loadtest init` writes the first two.

| Key | Example | Meaning |
|---|---|---|
| `LOADTEST_USERS` | `1,10,30,50,100` | The stages `prepare` creates, one plan each. Add `b` for a burst start, for example `100b`: all users start within 3 s. The 1-user stage is always created. Empty: `1,10,30,50,100,100b` |
| `LOADTEST_GOALS` | `p95<=5s, errors<=1%` | The result goals. Metrics: `median`, `p90`, `p95`, `p99`, `max` (in `s` or `ms`), `errors` (in %), `qpm` (successful queries per minute). Empty: `loadtest run` gives no verdict, and the executive summary checks its built-in default thresholds |
| `LOADTEST_GOALS_<STAGE>` | `LOADTEST_GOALS_100U=p95<=8s` | Goals for one stage, on top of `LOADTEST_GOALS`. `<STAGE>` is the stage name in capitals, for example `100U` or `100B` |
| `LOADTEST_RAMP_SEC_PER_USER` | `1` | Seconds between two user starts (default 1) |
| `LOADTEST_THINK_SEC` | `0.75` | Pause before each query (default 0.75 s) |

The goals are checked on all samples of the stage. The report also shows how many distinct queries meet each latency goal on their own, names the 5 slowest that miss it, and gives a verdict per model in a run with several models. A missed goal is a result, not an error: `loadtest run` ends with exit code 0. With `--strict`, it ends with exit code 3, for use in scripts.

Each query has a timeout of 300 s. A query that takes longer fails with a timeout error and the user goes on with the next query, so one hanging query cannot stop the run. Change it with `loadtest run <stage> --timeout <seconds>`.

From 50 users, `loadtest run` shows how many queries it will send and asks for a yes. `--yes` skips the question.

### Several exports

Each export is its own query set, so exports from different days stay side by side. A new export becomes the current set; `loadtest use <set>` switches back. A new export takes over the keep or no decision for every query that you already reviewed in an earlier set. A query has the same id in every export, because the id comes from the statement text.

### What `share` sends

The ZIP file contains, for each run: the reports (HTML, Markdown and JSON), `run-info.json`, `run-window.json` with the XMLA host only, `results.csv` and `query-diagnostics.jsonl` without query text fields. It also contains the `set.json` of each set, with the export window and the models. It does not contain plans, exports, `review.csv`, `config/.env` or the Locust HTML report. Before it writes the file, `share` searches every file for the tokens and passwords of `config/.env`, and stops if it finds one.

## How the test works

Scope: one query set, from the export of the AtScale query log to the archived run. The step numbers match "Run a test".

```mermaid
---
title: Load test workflow (ISO 5807 flowchart)
---
flowchart TD
    S([Start]) --> A[Export queries<br/>1-setup/export-queries.py]
    A --> B[Review statements]
    B --> C[Step 0: Convert to XMLA envelopes<br/>2-convert/convert-queries.py]
    C --> D[Step 1: Generate Locust plans<br/>3-generate/generate-plans.py]
    D --> R[Step 2: Run one plan<br/>4-run/run-test.py]
    R --> Q{API token in<br/>config/.env?}
    Q -- Yes --> G[Step 3: Fetch AtScale diagnostics<br/>5-report/fetch-query-diagnostics.py]
    Q -- No --> H[Step 4: Build reports<br/>5-report/build-report.py]
    G --> H
    H --> I[Step 5: Archive run<br/>results-archive/]
    I --> N{Run the next scale?}
    N -- Yes --> R
    N -- No --> E([End])
```

You run the export, steps 0 and 1 once per query set. After that, one command per run does steps 2 to 5: `run-test.py`, on every OS.

A query set is one collection of queries with its own name, for example `Internet_Sales_20261209`. Each pipeline folder has one subfolder per set (`queries/1-extracted/<set>/`, `queries/2-converted/<set>/`, `queries/3-ready/locust/<set>/`), so a new export does not change older sets. The scripts use the set in `QUERY_SET` in `config/.env`. The `--set` option overrides it.

A query set can mix languages. MDX and DAX queries come from XMLA clients such as Excel and Power BI. SQL queries come from clients that connect to AtScale as a PostgreSQL database (the PostgreSQL wire protocol endpoint, also called PGWire). Each MDX or DAX query runs on `XMLA_ENDPOINT` over HTTP, each SQL query on `SQL_ENDPOINT` over the PostgreSQL wire protocol.

By default every virtual user sends every query of the set once, in a fixed order, with a 750 ms pause before each query. One new user starts every second. This is the pacing of the TPC-DS benchmark plan that AtScale uses, and it measures capacity: how the platform behaves with N queries in flight. To measure what N real users experience, use think time instead (see [Pacing](#pacing)).

## Differences from the JMeter version

The export, review, convert, report, archive and share steps are the same code as in the [JMeter version](https://github.com/muellermarco/atscale-xmla-jmeter-loadtest-public), and both versions read the same `config/.env`. A virtual user does the same work in both: every query once, in the same order, with the same pause and ramp-up. The differences:

| Item | JMeter version | This version |
|---|---|---|
| Load generator | Apache JMeter 5.6.3 (Java) | Locust 2.48.0 (Python, gevent) |
| Installation | Java and JMeter; bundled for Windows | `pip install` into `.venv/` (`loadtest setup`); about 40 MB instead of about 200 MB |
| Plans | `.jmx` files in `queries/3-ready/jmeter/<set>/` | `.json` files in `queries/3-ready/locust/<set>/` |
| Run script | `run-test.sh` and `run-test.bat` | `run-test.py` on every OS |
| SQL client | PostgreSQL JDBC driver | `scripts/lib/pgwire.py` (PostgreSQL wire protocol, no driver) |
| SQL session settings | Before every SQL query | Once per user connection |
| Client timings | `results.jtl` | `results.csv`, with the JTL columns that the reports read |
| Live view | JMeter GUI (`open-in-gui`) | Locust web UI (`--ui`) |
| More load per machine | Bigger Java heap (`HEAP`) | More processes (`--processes N`, not on Windows) |
| Soak test | Generate a plan with more cycles | `--duration 2h` on any plan |

The timings of the two versions are close, but not identical: each client measures with its own HTTP stack. Compare runs of one version with each other, not across versions.

## Requirements

| Component | Version | Note |
|---|---|---|
| AtScale | Container (Kubernetes) installation | Needs the Container API (`/v1/query`), and the XMLA endpoint or the PostgreSQL wire protocol endpoint (for SQL) |
| Python | 3.10 or later | The export, convert and report steps use only the standard library |
| Locust | 2.48.0 | Installed with its packages into `.venv/` from `requirements.txt` by `loadtest setup`. Needs internet access, a PyPI mirror (`PIP_INDEX_URL`) or wheel files in `vendor/wheels/` |
| Postman or newman | any current | Optional, for single queries by hand |

You also need:
- An AtScale API token and the XMLA URL of the instance. Both come from your AtScale user profile.
- The catalog name and the model name the queries target.
- For the query export: admin access to the Keycloak realm of AtScale, or an admin who gives you one client secret (see [Get the engine client secret](#get-the-engine-client-secret)).

One Locust process handles 100 users easily, because the users wait for AtScale most of the time. The scripts were tested on macOS. They are written for Windows and Linux too, but are not yet tested there.

## Make your own copy

Your copy will hold query text from your models, and the query text can contain real filter values. Keep your copy private.

If you use GitHub and the GitHub CLI (`gh`), use the script:

1. Run `git clone https://github.com/muellermarco/atscale-loadtest-locust-public.git`.
2. In the clone, run `GH_OWNER=<your-github-org> scripts/new-customer-repo.sh <short-name>`.

   Result: the private repository `<your-github-org>/atscale-loadtest-locust-<short-name>` and a local clone next to this one.

The script sets this repository as the `upstream` remote, blocks pushes to it, and changes `.gitignore` so that your query sets, plans and archived results can be committed in your private copy.

With another git host, do the same by hand:

1. Create an empty private repository on your git host.
2. Run `git clone https://github.com/muellermarco/atscale-loadtest-locust-public.git atscale-loadtest`.
3. Run `cd atscale-loadtest`.
4. Run `git remote rename origin upstream`.
5. Run `git remote set-url --push upstream DISABLED`.
6. Run `git remote add origin <your-private-repo-url>`.
7. Run `git push -u origin master`.

To get later fixes from AtScale, run `git fetch upstream` and then `git merge upstream/master` in your copy.

## Install

All commands run from the repository root.

1. Install Python 3.10 or later. On macOS run `brew install python`. On Windows, use the installer from https://www.python.org and select `Add python.exe to PATH`.
2. Run `python3 --version` (Windows: `python --version`).

   Result: Python 3.10 or later.
3. Run `./loadtest.sh setup` (Windows: `loadtest.bat setup`).

   Result: `Locust 2.48.0 is ready in .venv`.

On Debian and Ubuntu, install the `python3-venv` package before step 3.

Behind a proxy, set `HTTPS_PROXY` for pip, or set `PIP_INDEX_URL` to your PyPI mirror. Without internet access on the test machine:

1. On a machine with internet access and the same OS and Python version, run `python3 -m pip download -r requirements.txt -d vendor/wheels`.
2. Copy the folder `vendor/wheels/` to the test machine, into the repository.
3. Run `loadtest setup`.

   Result: pip installs from `vendor/wheels/` only.

Without `loadtest`, create the environment by hand: `python3 -m venv .venv`, then `.venv/bin/pip install -r requirements.txt` (Windows: `.venv\Scripts\pip install -r requirements.txt`).

## Configure the connection

1. Copy the template: `cp config/.env.example config/.env` (Windows: `copy config\.env.example config\.env`).
2. Open `config/.env` and fill in the values in the table below.

`config/.env` is in `.gitignore`. Never commit it, because it holds your tokens.

| Variable | Used by | Value |
|---|---|---|
| `ATSCALE_API_BASE` | Export, diagnostics, discovery | `https://<your-atscale-host>` |
| `ATSCALE_API_TOKEN` | Export, diagnostics, discovery | Your API token, see below |
| `ATSCALE_ENGINE_USER` | Export | The user the export acts as. Give this user only the role `queries_view` |
| `ATSCALE_ENGINE_CRED` | Export | Secret of the Keycloak client `atscale-engine`, see [Get the engine client secret](#get-the-engine-client-secret) |
| `XMLA_ENDPOINT` | Run (MDX, DAX) | `https://<your-atscale-host>/engine/xmla/<xmla-token>` |
| `SQL_ENDPOINT` | Run (SQL) | `jdbc:postgresql://<your-atscale-host>:15432/atscale_catalogs`, see [Set up the SQL connection](#set-up-the-sql-connection) |
| `SQL_USER` | Run (SQL) | The AtScale user the SQL queries run as |
| `SQL_PAT` | Run (SQL) | The access token of `SQL_USER`, used as the password |
| `ATSCALE_SCHEMA` | Convert, run | The catalog name that contains the model. Not used for a set with several catalogs |
| `ATSCALE_TABLE` | Export, run | The model name, or a comma list of models, see [Test several models in one run](#test-several-models-in-one-run) |
| `ATSCALE_MODEL_LABEL` | Export (optional) | The model label, if the query log shows the label and not the name |
| `QUERY_SET` | All steps | The query set you work on |
| `ATSCALE_CATALOG_ID`, `ATSCALE_MODEL_ID` | Export, diagnostics (optional) | Catalog and model GUIDs to filter the query log. Empty means no id filter |
| `CA_BUNDLE`, `HTTPS_PROXY` | Run (optional) | See [Set up the network for the load](#set-up-the-network-for-the-load-optional) |
| `LOCUST_ARGS` | Run (optional) | Extra Locust options for every run, for example `--web-port 8090` |

`config/.env.example` explains each variable. Its example values point to an AtScale demo instance. Replace all of them with the values of your instance.

### Get the API token and the XMLA URL

In AtScale, click the profile icon (top right). The panel has an `API Token` section and an `XMLA` section. Use the eye icon to show a token and the copy icon to copy it.

- Put the API token in `ATSCALE_API_TOKEN`.
- Put the XMLA token into the URL: `XMLA_ENDPOINT=https://<your-atscale-host>/engine/xmla/<xmla-token>`.

The test queries run as the user who created the XMLA token, with that user's security. A wrong or expired XMLA token gives HTTP 404 on every request. To rotate a token, use `Revoke token` in the same panel.

### Set up the SQL connection

You need this only if the query set has SQL queries. The Locust users connect to the PostgreSQL wire protocol endpoint of AtScale with the small client in `scripts/lib/pgwire.py`. It needs no driver.

1. Set `SQL_ENDPOINT` to the URL of the endpoint, for example `jdbc:postgresql://<your-atscale-host>:15432/atscale_catalogs`. The JDBC form is kept, so the same value works in JDBC tools.
2. Set `SQL_USER` to the AtScale user that the SQL queries run as.
3. Set `SQL_PAT` to the access token of that user.

The queries run with the security of `SQL_USER`. Each virtual user opens its own connection, as each BI client does. The run gives the three values to Locust in its environment, not on the command line, so the token does not show in the process list.

TLS works as in the PostgreSQL JDBC driver. Without `sslmode`, the client uses TLS when the server offers it, without a certificate check (`prefer`). Add `?sslmode=verify-full` to the URL to check the certificate, `?sslmode=require` to refuse a connection without TLS, or `?sslmode=disable` for no TLS.

Over this endpoint, AtScale shows each catalog as a schema and each model as a table. A SQL query reads from `"<catalog>"."<model>"`, for example `"Sales Insights - SF"."Internet Sales"`. The plans replace these two names with `ATSCALE_SCHEMA` and `ATSCALE_TABLE` at run time, as they do for MDX and DAX.

### Set up the network for the load (optional)

Every client of the test checks the TLS certificate of AtScale the same way: `loadtest check`, the export, the Locust users and the diagnostics. They trust the operating system's certificate store, the certifi bundle that comes with Locust, and the PEM file in `CA_BUNDLE`, if you set one. On Windows, a company root CA that Windows trusts therefore works without `CA_BUNDLE`. `loadtest check` shows the trust sources in the line `TLS trust`.

- If AtScale uses a certificate from a CA that the operating system does not trust, set `CA_BUNDLE` in `config/.env` to a PEM file with that CA. `CA_BUNDLE` adds to the other sources.
- On Windows, you can export the trusted root CAs of the machine to a PEM file with PowerShell, in the repository folder:

  ```powershell
  Get-ChildItem Cert:\LocalMachine\Root, Cert:\CurrentUser\Root |
    ForEach-Object { "-----BEGIN CERTIFICATE-----"; [Convert]::ToBase64String($_.RawData, 'InsertLineBreaks'); "-----END CERTIFICATE-----" } |
    Set-Content -Encoding ascii config\ca-bundle.pem
  ```

  Then set `CA_BUNDLE` to the full path of `config\ca-bundle.pem`.
- If the test machine reaches AtScale only through a proxy, set `HTTPS_PROXY=http://<proxy-host>:<port>`. A proxy with a user name and password is not supported. The SQL connections do not use the proxy.
- For a demo instance with a self-signed certificate, add `--insecure` to the `loadtest` command. This turns off the certificate check for every request. Do not use it for a customer instance.

### Find the catalog and model names

Run the discovery script (add `--insecure` if the instance uses a self-signed certificate):

```bash
python3 scripts/1-setup/discover-target.py
```

Windows: `python scripts\1-setup\discover-target.py`

Result: a list of every catalog and model the XMLA endpoint can reach. The script marks the pair that matches `config/.env` and prints the `ATSCALE_CATALOG_ID` and `ATSCALE_MODEL_ID` lines to paste.

Use the catalog name, not the GUID, in `ATSCALE_SCHEMA`. XMLA knows catalogs by name only and answers `Couldn't find schema named <id>` for a GUID.

## Export the queries

`scripts/1-setup/export-queries.py` builds the query set from the AtScale query log. It keeps the successful user queries of one or more models in a time window, takes the inbound MDX, DAX and SQL text, groups identical statements, and sets `weight` to the number of times each statement ran.

The script recognises inbound SQL by the language in the query log, or by a statement that starts with `SELECT` or `WITH` and has no MDX keywords. It drops the catalog lookups that BI tools send over the PostgreSQL wire protocol (`pg_catalog`, `information_schema`, `SET`, `SHOW`), because they do not read the model.

The public query APIs log only the outbound SQL, not the inbound query text. The script therefore reads the text from the internal API behind the AtScale Queries screen. This API is not documented and can change between AtScale versions. It needs a token from Keycloak, which the script gets with the `ATSCALE_ENGINE_USER` and `ATSCALE_ENGINE_CRED` values.

1. In `config/.env`, fill in `ATSCALE_API_BASE`, `ATSCALE_API_TOKEN` and `ATSCALE_TABLE`.
2. In `config/.env`, fill in `ATSCALE_ENGINE_USER` and `ATSCALE_ENGINE_CRED`.
3. Optional: set `ATSCALE_CATALOG_ID` and `ATSCALE_MODEL_ID` to filter on ids.
4. If the query log shows the model label (for example "Sales Margin Analytics" for `sales_margin_analytics`), set `ATSCALE_MODEL_LABEL`.
5. Pick a window with normal user traffic, for example the last 5 working days.
6. Run the export:
   ```bash
   python3 scripts/1-setup/export-queries.py --days 7
   ```
   Windows: `python scripts\1-setup\export-queries.py --days 7`

   Result: a new query set `<model>_<YYYYMMDD>` with `queries/1-extracted/<set>/export.json`, `set.json` and a summary of statements, languages and weights. An export with several models is called `multi_<YYYYMMDD>`.
7. Open `export.json` and remove one-off exploration, `DRILLTHROUGH` queries and test traffic.
8. In `config/.env`, set `QUERY_SET` to the set name.
9. Continue with step 0 in [Run a test](#run-a-test).

Useful options:

| Option | Effect |
|---|---|
| `--model <list>` | Models to export, instead of `ATSCALE_TABLE`. See [Test several models in one run](#test-several-models-in-one-run) |
| `--set <name>` | Choose the set name |
| `--replace` | Overwrite a set that already has an export |
| `--start`, `--end` | Fixed window, ISO time in UTC |
| `--language SQL` | Only some languages: `MDX`, `DAX`, `SQL` or a list such as `MDX,DAX`. Default `ALL` |
| `--user <list>` | Only queries that these users ran: user names or ids from the query log, for example `anna,ben`. Upper and lower case do not matter |
| `--top N` | Keep the N most frequent statements |
| `--min-count 2` | Drop statements that ran only once |
| `--format csv` | Write CSV instead of JSON |
| `--workers N` | Parallel text calls, default 4 |
| `--insecure` | Accept a self-signed certificate |

The script leaves out the last 15 minutes by default (`--exclude-last-minutes`), because your own discovery and test queries are logged as user queries too. It never exports the `queryText` of a subquery: that is the outbound SQL that AtScale sent to the warehouse.

With `--user`, `weight` counts only the executions of those users. `GET /v1/query` reports the user of each query. If a source does not report users, the script skips that source and does not export the queries of everyone. `set.json` records the user names; `loadtest share` replaces them with their number. The load test still sends every query as the user in the XMLA or SQL connection, so the row-level security of that user applies.

If the script finds no statement text, it exits with code 2 and writes the raw records to `results/export-raw.json`. In that case, capture the statements at the client instead: Power BI Desktop Performance Analyzer ("Copy query") for DAX, SQL Server Profiler or an Excel OLAP add-in for MDX. Write them in the [query file format](#query-file-format) with `weight` 1. Your AtScale contact can also help to rebuild statements from the query log.

### Get the engine client secret

`ATSCALE_ENGINE_CRED` is the client secret of the Keycloak client `atscale-engine`. With this secret, a program can act as any AtScale user. Keep it out of git, chats and shared files. If you do not have admin access to Keycloak, ask your AtScale administrator for the secret.

Caution: do not click `Regenerate`. AtScale uses this secret. A new secret can stop AtScale from working until it is configured again.

1. Open the Keycloak admin console at `https://<your-atscale-host>/auth/admin/`.
2. Log in with a Keycloak admin user.
3. Select the realm `atscale` (display name "AtScale").
4. In the left menu, click `Clients`.
5. Click the client `atscale-engine`.
6. Open the `Credentials` tab.
7. Next to `Client Secret`, click the copy icon.
8. In `config/.env`, paste the value after `ATSCALE_ENGINE_CRED=`.

![Keycloak admin console, client atscale-engine, Credentials tab: the copy icon next to Client Secret](docs/img/keycloak-atscale-engine-secret.png)

## Test several models in one run

One query set can hold the queries of several models in several catalogs, for example the models behind all the dashboards of one department. Each query then runs against the catalog and model it was logged under, and the report shows the results per catalog and model.

A model name alone can be ambiguous: the same model often exists in several catalogs, for example one per Git branch or per data platform. Name the catalog too when you want only one of them.

1. In `config/.env`, set `ATSCALE_TABLE` to a comma list. Each entry is `<model>` (that model in every catalog) or `<catalog>/<model>` (that model in one catalog):
   ```
   ATSCALE_TABLE=internet_sales_catalog_main/internet_sales,TPC-DS Benchmark Model
   ```
   You can also pass the list with `--model "..."`. Names are compared without case.
2. Run the export as in [Export the queries](#export-the-queries).

   Result: the set `multi_<YYYYMMDD>`. The summary lists each catalog and model with its number of statements. Each record has `catalogName` and `modelName`.
3. If the summary shows a warning about dropped records, check the catalog GUIDs it names. The script drops records of catalogs that `GET /v1/catalogs` does not list, because their catalog was deleted or the token cannot see it. An export of one plain model name keeps these records, as before, and convert gives them `ATSCALE_SCHEMA`.
4. Convert and generate as for one model (steps 0 and 1 of [Run a test](#run-a-test)).

   Result: each request has its own catalog. Each plan has one variable pair per target, `CatalogName_1` and `ModelName_1`, `CatalogName_2` and `ModelName_2`, and so on. The `targets` list of the plan names the catalog and model of each number.
5. Run the plan as usual.
6. Open the report. `summary-report.md` has a "Per-target breakdown" table, and the executive summary lists each catalog and model under "Model coverage".

What changes for a set with several targets:

| Item | One target | Several targets |
|---|---|---|
| Catalog in the requests | `ATSCALE_SCHEMA` | `catalogName` of each record |
| Plan variables | `CatalogName`, `ModelName` | `CatalogName_N`, `ModelName_N`, numbered in sorted catalog and model order |
| Values the run passes | `ATSCALE_SCHEMA`, `ATSCALE_TABLE` | None: the plan keeps the logged names |
| `ATSCALE_CATALOG_ID`, `ATSCALE_MODEL_ID`, `ATSCALE_MODEL_LABEL` | Used | Ignored by the export, with a warning |

To run one target against another catalog, for example a development branch, override its variable at run time:

```bash
loadtest run 10u --var CatalogName_2=tpcds_benchmark_dev
```

To make the change permanent in the requests, convert with `--xmla-catalog <source>=<copy>` or `--model-override <source>=<copy>`. A plain `--xmla-catalog <name>` or `--model-override <name>` would send every target to the same catalog or model, so the script refuses it for a set with several targets.

Without `GET /v1/catalogs` (for example, an API token without access), the export cannot read catalog names. It then still works for one catalog, and convert uses `ATSCALE_SCHEMA`. A `<catalog>/<model>` entry needs the catalog names, so the export stops with an error.

`examples/multi-target/` shows a set with two catalogs: the export, the 10-user plan, the manifest and the Postman collection.

## Run a test

macOS and Linux commands come first. The Windows commands use `python` instead of `python3` and backslashes in paths.

Caution: a load test sends many queries to your data warehouse. Each query that misses the AtScale aggregates costs warehouse compute. Agree on the test window with the owners of the AtScale instance and the warehouse, and start with the smallest plan.

### Step 0: Convert the queries into requests

This step turns the export of one query set into one request file and one `.meta.json` file per query, in `queries/2-converted/<set>/`. An MDX or DAX query becomes an XMLA `Execute` request (an `.xml` file). A SQL query becomes a `.sql` file with the statement as it is.

1. Check that `ATSCALE_SCHEMA` in `config/.env` names the catalog that contains the model. For a set with one catalog, every request gets this catalog. If it differs from the catalog the queries were logged on, the script warns. Empty `ATSCALE_SCHEMA` to use the logged catalog.
2. Run the conversion:
   ```bash
   python3 scripts/2-convert/convert-queries.py from-json --source atscale-query-log --replace
   ```
   Windows: `python scripts\2-convert\convert-queries.py from-json --source atscale-query-log --replace`

   Result: one `.xml` or `.sql` file and one `.meta.json` file per query in `queries/2-converted/<set>/`.

Without file names, the script reads every export in `queries/1-extracted/<set>/`. For a CSV export, use `from-csv`. If the folder already has requests, the script stops: `--replace` empties it first, `--append` adds to it. To replay the set on a copy of the model with another name, add `--model-override <model-name>` (see [Query file format](#query-file-format)).

A set with several catalogs ignores `ATSCALE_SCHEMA`: each request gets the catalog its query was logged under. See [Test several models in one run](#test-several-models-in-one-run).

### Step 1: Generate the Locust plans

This step writes one Locust plan per scale into `queries/3-ready/locust/<set>/`. A plan is a JSON file with the stage shape (users, ramp-up, pause) and every query of the set with its request: the XMLA envelope for MDX and DAX, the statement for SQL.

1. Run the generator:
   ```bash
   python3 scripts/3-generate/generate-plans.py --all-stages --catalog-default SET_CATALOG_NAME --model-default SET_MODEL_NAME
   ```
   Windows: the same line with `python scripts\3-generate\generate-plans.py`.

   Result: the plans for 1, 10, 30, 50 and 100 users and the 100-user burst plan.

`--all-stages` makes one plan for each row of `scripts/defaults/stages-loadtest-allqueries.csv` that has a `plan_file`. All plans of one call use the same query order, so `Q01` is the same query in every plan. The placeholders `SET_CATALOG_NAME` and `SET_MODEL_NAME` keep your real names out of the plan files. The run fills them in from `config/.env`.

To add a scale, add a row with a new `stage` id and a `plan_file` to the stages file, and run the generator again. Do not edit a plan by hand. Generate it again instead. `loadtest prepare` does this step for you, with the stages of `LOADTEST_USERS`.

### Step 2: Run one plan

Each run starts Locust without its web UI. When the last user has sent its last query, the run script does steps 3 to 5 by itself and prints the main numbers: samples, errors, median, P95, slowest request, throughput and the SLA result.

The run script needs only the settings of the requests in the plan: `XMLA_ENDPOINT` for MDX and DAX, `SQL_ENDPOINT`, `SQL_USER` and `SQL_PAT` for SQL. It stops with a message if one is missing.

Run one plan per run, smallest scale first. `loadtest run <stage>` is the short form: it runs the preflight check and then the command below. Replace `<set>` with your query set.

On macOS and Linux:

```bash
.venv/bin/python scripts/4-run/run-test.py queries/3-ready/locust/<set>/loadtest-1u-allqueries.json
.venv/bin/python scripts/4-run/run-test.py queries/3-ready/locust/<set>/loadtest-10u-allqueries.json
.venv/bin/python scripts/4-run/run-test.py queries/3-ready/locust/<set>/loadtest-100u-burst.json
```

On Windows:

```bat
.venv\Scripts\python scripts\4-run\run-test.py queries\3-ready\locust\<set>\loadtest-1u-allqueries.json
.venv\Scripts\python scripts\4-run\run-test.py queries\3-ready\locust\<set>\loadtest-10u-allqueries.json
.venv\Scripts\python scripts\4-run\run-test.py queries\3-ready\locust\<set>\loadtest-100u-burst.json
```

The 30, 50 and 100-user plans work the same way. The burst plan starts all 100 users within 3 seconds. It tests many dashboards that refresh at the same time.

Locust starts all users of a plan at once, and each user waits for its place in the ramp-up before its first query: user i starts after i × ramp-up / users seconds. This is how a JMeter thread group ramps up. Locust's own spawn rate is not used, because Locust starts a new user each time one finishes before the spawn ends.

Press Ctrl+C to stop a run early. Locust ends the queries in flight, and the run script builds the report from the queries done so far.

#### Cache and aggregate switches

Every plan sends three AtScale XMLA properties with each MDX and DAX request. On each user's SQL connection, it sends two session settings before the first query: `set use_local_cache` and `set create_aggregates`, as the AtScale TPC-DS benchmark plan does over JDBC. You choose the values with `--mode`:

| Mode | Query cache and aggregate cache | Use aggregates | Build new aggregates | Use it to measure |
|---|---|---|---|---|
| `cache` (default) | ✓ | ✓ | ✓ | Normal operation |
| `nocache` | ✗ | ✓ | ✓ | Aggregate performance without result caching |
| `noaggs` | ✗ | ✗ | ✗ | The warehouse alone, without AtScale acceleration |

For example, 10 users without the cache:

```bash
loadtest run 10u --mode nocache
.venv/bin/python scripts/4-run/run-test.py queries/3-ready/locust/<set>/loadtest-10u-allqueries.json --mode nocache
```

Caution: `noaggs` sends every MDX and DAX query to the warehouse tables. This mode costs the most warehouse compute.

For SQL requests the switches work like this:

| Mode | `use_local_cache` | `create_aggregates` | Note |
|---|---|---|---|
| `cache` | `true` | `true` | |
| `nocache` | `false` | `true` | |
| `noaggs` | `false` | `false` | SQL has no setting to stop the use of existing aggregates, so SQL queries still use them |

These settings come from the AtScale JDBC endpoint of the TPC-DS plan. They are not yet confirmed on the PostgreSQL wire protocol endpoint. If AtScale rejects a setting, the SQL queries still run, and Locust logs a warning: `SQL session setting ... failed`.

The report shows the cache hit rate that AtScale measured, so you can check that a switch had an effect.

#### Run options

`loadtest run` and `run-test.py` take the same options:

| Option | Effect |
|---|---|
| `--mode cache\|nocache\|noaggs` | The cache and aggregate switches, see above |
| `--timeout <seconds>` | Seconds before a query fails with a timeout (default 300) |
| `--ui` | Opens the Locust web UI at `http://127.0.0.1:8089` with live charts. The test starts at once; the UI stays open 10 minutes after the last user finished, or until you press Ctrl+C, and then the report is built |
| `--processes <n>` | Runs the users in n Locust processes, to use more CPU cores. Not on Windows. One process is enough for 100 users; use this only when Locust warns about high CPU usage |
| `--duration <time>` | Soak test: every user repeats the query sequence until the time ends, for example `30m` or `2h` |
| `--var <name>=<value>` | Changes a plan variable for this run: `CatalogName`, `ModelName`, `CatalogName_N`, `ModelName_N` or `Label` |
| `--insecure` | No TLS certificate check (self-signed demo instances only) |
| `--label <text>` | The suffix of the archive folder (default: the mode). A label that starts with `warmup` marks a warm-up run for the value report |
| `--skip-diagnostics` | `run-test.py` only: does not call the AtScale API after the run |

To change the user count, add the count to `LOADTEST_USERS` and run `loadtest prepare` again.

### Steps 3 to 5: diagnostics, report and archive

The run script calls `scripts/5-report/process-results.py`, which does these steps:

- Step 3 fetches AtScale's own timings for every query of the run from the Query Monitor Data API and writes `results/query-diagnostics.jsonl`. It runs only when `ATSCALE_API_BASE` and `ATSCALE_API_TOKEN` are set.
- Step 4 joins the client timings with the AtScale timings and writes the reports to `results/` (see [Read the results](#read-the-results)). Without diagnostics, the report uses the client timings only.
- Step 5 copies `results/` to `results-archive/<YYYYMMDD-HHMM>_<set>_<plan>_<mode>/` and adds `run-info.json` with the plan, the run window, the catalog, the model and the main numbers.

A failed diagnostics call does not stop the report or the archive. The console and `run-info.json` say what happened.

`results/` holds only the latest run, and the next run overwrites it. Keep the folders in `results-archive/`.

To repeat steps 3 to 5 by hand, for example when the token was missing during the run:

```bash
python3 scripts/5-report/process-results.py
```

To rebuild only the report and archive it again under a new label:

```bash
python3 scripts/5-report/process-results.py --skip-diagnostics --label rebuilt
```

## Read the results

Open `executive-summary.html` in the archive folder of the run first.

| File | Content |
|---|---|
| `executive-summary.html`, `.json` | One page: PASS or FAIL against the SLA, percentile curve, pacing, requests in flight |
| `summary-report.md`, `.html` | Per stage: users, throughput, P50, P95, P99, errors, AtScale phase breakdown, cache hit rate |
| `atscale-dashboard.html` | AtScale timings per query and phase: where the bottleneck is (queue inside AtScale, warehouse queue, warehouse execution or engine), a histogram of query durations, and the phases of the slowest queries. Works with one run |
| `locust-report.html` | The Locust HTML report: requests, failures and response times per query, and charts over time |
| `summary.json` | Per-stage rows for your own analysis |
| `run-info.json` | Plan, run window, catalog, model, mode, Locust version and main numbers |
| `results.csv` | One row per query: start time, elapsed ms, label, success, response code and message, user, AtScale query id |

The default SLA is 99 % successful requests, P95 under 5 s, P99 under 10 s, at least 10 successful queries per second, and at least 90 % of the MDX and DAX requests matched to AtScale diagnostics. Change the thresholds with `--sla-success-rate`, `--sla-p95-ms`, `--sla-p99-ms`, `--sla-min-qps` and `--sla-min-coverage` of `scripts/5-report/build-report.py`.

### Find the bottleneck

Latency alone does not say where the time goes. Each AtScale query is either answered from an aggregate or from the cache, or AtScale sends SQL to the warehouse. The report splits the AtScale time of each query into four phases, from the [Query Monitor Data](https://documentation.atscale.com/container-api/get-query-monitor-data) endpoint:

| Phase | What it measures | AtScale field |
|---|---|---|
| Inbound query | From the arrival of the request to the start of planning | `queryPrePlanningDuration` |
| Planning | Choice of aggregate or base table, join planning | `queryPlanningDuration` |
| Outbound | Wait for and run the SQL on the warehouse or the cache | `subqueriesWallRunningDuration` |
| Result processing | AtScale work after the SQL returns | `subqueriesWallDuration` |

Compare the phases across the user counts:
- If Outbound grows and Planning stays flat, the warehouse is the limit.
- If Planning grows, the AtScale engine is the limit.
- The warehouse wait (`warehouse_wait_ms`, from `subqueriesFirstWaitDuration`) shows how long a query waited before its SQL started. Check the warehouse console too, because this value does not show the warehouse queue or autoscaling.
- A large gap between the client time and the AtScale time is network or gateway time outside AtScale.

We derived the Outbound and Result processing mapping from real queries. It is not yet confirmed for queries with more than one subquery.

To compare two runs, keep the AtScale engine settings the same. `engine-settings.txt` lists the connection pool settings of our reference runs.

To compare the test load with real usage, run `python3 scripts/5-report/baseline-query-volume.py --days 1`. It writes the real query volume of the last day to `results/baseline-query-volume.json`.

## Show the value of AtScale

The value report compares runs of one query set. It shows how much waiting time the AtScale aggregates save, how much warehouse query time they save, and whether query times stay stable as users grow. It is written for the customer: page 1 has the result for an executive, and the appendix has the numbers behind it for an architect.

Caution: the suite sends every query of the `noaggs` steps to the warehouse tables. This costs the most warehouse compute. Agree on the test window with the warehouse owner.

1. Add `1`, `10` and `50` to `LOADTEST_USERS` in `config/.env`.
2. Run `loadtest prepare`.
3. Optional: set the inputs for the yearly projection (see the table below).
4. Run `loadtest suite value`.
   Result: the command lists the runs and the query count, asks once, runs the stages, and builds the report.
5. Open `results-archive/value_<YYYYMMDD-HHMM>_<set>/value-report.html`.

The suite runs these stages in this order:

| Step | Stage | Mode | Why |
|---|---|---|---|
| 1 | 1u | `nocache`, label `warmup-nocache` | First touch: AtScale builds the aggregates while the queries arrive |
| 2, 3 | 1u, 10u | `noaggs` | The warehouse alone, the baseline for the savings |
| 4 to 6 | 1u, 10u, 50u | `nocache` | Aggregates without the result cache, the stability curve |
| 7 (with `--with-cache`) | 50u | `cache` | Normal operation with the result cache |

The suite has no `noaggs` run at 50 users, because it is expensive and can time out.

You can also run the stages one by one with `loadtest run`, then run `loadtest value`. The report takes the latest archived run for each mode and user count of the set.

How the report calculates the numbers:
- The report matches each query across runs by its query id. Saved time is the mean time in `noaggs` minus the mean time in `nocache`, at the same user count. The headline comes from 1 user.
- User wait time comes from the client timings. Warehouse time comes from the AtScale Outbound phase, so it needs the AtScale diagnostics.
- A query that is faster without aggregates counts as a negative saving. The report says how many there are.
- Stability passes when the P95 at the most users is at most 1.5 times the P95 at 1 user, and no `nocache` run has more than 1 % errors.
- A section without the runs it needs says "not measured" and gives the command for the missing run. The report does not estimate the missing numbers.

These optional keys in `config/.env` set the projection and the goals. `build-value-report.py` takes the same values as flags, for example `--current-p95 12s`.

| Key | Example | Meaning |
|---|---|---|
| `VALUE_QUERIES_PER_DAY` | `4000` | Real queries per day. Empty: the report reads `results/baseline-query-volume.json` from `baseline-query-volume.py --days 30`. Without either, the report has no yearly projection |
| `VALUE_WORKING_DAYS` | `250` | Working days per year (default 250) |
| `VALUE_WAREHOUSE_EUR_PER_HOUR` | `8` | Warehouse price per hour. Empty: the report shows no euro figure. The figure is an upper bound, because billing depends on uptime and concurrency |
| `VALUE_CURRENT_P95`, `VALUE_CURRENT_LABEL` | `14s`, `SSAS today` | The P95 of the current solution, as a reference line in the chart |
| `VALUE_STABILITY_MAX_RATIO` | `1.5` | The stability goal: P95 at the most users divided by P95 at the fewest |
| `VALUE_MAX_ERROR_PCT` | `1` | The highest error rate, in %, that still passes |

`examples/5-value-synthetic/` has a value report built from synthetic runs.

## Query file format

If you do not use the export script, deliver the queries as a JSON or CSV file with one record per query, and copy it to `queries/1-extracted/<set>/`. `examples/1-extracted/` has one JSON and one CSV example on the public Internet Sales sample model. `examples/README.md` shows what each step reads and writes.

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Unique id of the query |
| `sql` | yes | The statement text, MDX or DAX |
| `language` | yes | `MDX`, `DAX` or `SQL` |
| `catalogId` | yes | Catalog GUID. Stored in `.meta.json` only, not sent to XMLA |
| `modelId` | yes | Model GUID. Stored in `.meta.json` only |
| `modelName` | yes | Model name |
| `catalogName` | no | Catalog name, as XMLA knows it. Required when the file has queries of more than one catalog. `export-queries.py` fills it in |
| `weight` | yes | How often the query ran, integer of 1 or more. Only the smoke test uses it. The load plans run every query once per user |
| `queryKind` | no | Free label, for example `InboundSemanticMdx` |
| `source` | no | Free note on where the query came from |

JSON is an array of objects with these keys. CSV has a header row with these column names. The `sql` column contains line breaks and commas, so quote it as RFC 4180 describes. Then convert the file:

```bash
python3 scripts/2-convert/convert-queries.py from-json --source customer-file
python3 scripts/2-convert/convert-queries.py from-csv --source customer-file
```

For a file with one catalog, the catalog of every request comes from `ATSCALE_SCHEMA` in `config/.env` (or `--xmla-catalog`), else from `catalogName`. It never comes from `catalogId`. For a file with several catalogs, each request gets its own `catalogName`. The model name comes from the statement: MDX has it in `FROM [<model>]`, SQL in `"<catalog>"."<model>"`, and for DAX the script puts `modelName` into the `<Cube>` property. To replay the set on a copy of the model with another name, add `--model-override <model-name>`. The script then changes the model name in all three languages and keeps the original name in `.meta.json`. It does not rename dimensions or measures, so a query that uses objects the copy does not have fails at run time. In a set with several models, give `--model-override <source>=<copy>` once per model to retarget, and `--xmla-catalog <source>=<copy>` once per catalog.

The query files, the converted requests, the plans and the Postman collection can contain real filter values from your production data. This repository's `.gitignore` keeps them out of git. In your private copy, commit them only if your data policy allows it.

## Run single queries in Postman

`scripts/3-generate/generate-postman.py` writes a Postman collection with every MDX and DAX query of a plan as one request, in the same order as the plan. Postman sends only HTTP, so the script skips SQL queries and says how many it skipped. Each request asserts HTTP 200 and no SOAP fault, and logs the AtScale `queryId` to the console.

1. Generate the collection after step 1:
   ```bash
   python3 scripts/3-generate/generate-postman.py
   ```
   Result: `queries/3-ready/postman/<set>/<set>.postman_collection.json`, built from the 1-user plan.
2. In Postman, import the collection (`File` > `Import`).
3. Import `queries/3-ready/postman/atscale-xmla.postman_environment.json.example` as an environment.
4. In the environment, set `XMLA_ENDPOINT`, `CatalogName` (the value of `ATSCALE_SCHEMA`) and `ModelName` (the value of `ATSCALE_TABLE`). A collection from a multi-target plan has `CatalogName_1`, `ModelName_1`, `CatalogName_2` and so on instead, with the logged catalogs and models as values. Postman puts these values into the XML body as they are, so type `&` as `&amp;` and `<` as `&lt;` if a name contains them. The Locust run escapes them for you.
5. Optional: set `QueryCacheFlag`, `UseAggregatesFlag` and `GenerateAggregatesFlag` to `false` (default `true`), as the modes of the run do.
6. Send single requests, or run the collection with the Collection Runner.

With newman on the command line (add `--insecure` if the certificate is not trusted by Node.js):

```bash
set -a; . config/.env; set +a
newman run queries/3-ready/postman/<set>/<set>.postman_collection.json \
  --env-var "XMLA_ENDPOINT=$XMLA_ENDPOINT" \
  --env-var "CatalogName=$ATSCALE_SCHEMA" --env-var "ModelName=$ATSCALE_TABLE"
```

## Run from Airflow

[deploy/airflow/](deploy/airflow/README.md) runs the load test from Apache Airflow on AKS. A daily DAG exports a fresh query set and runs the smoke test. A second DAG, triggered by hand, runs the load stages. Each run starts one Kubernetes pod and stores the query sets and results in Azure Blob Storage.

## Reference: plans, pacing and diagnostics

You do not need this section for a normal run.

### Plans

| Plan | Stage id | Users | Pause before each query | Ramp-up | Requests |
|---|---|---|---|---|---|
| `loadtest-1u-allqueries.json` | `loadtest-1u` | 1 | 0.75 s | 1 s | 1 × queries |
| `loadtest-10u-allqueries.json` | `loadtest-10u` | 10 | 0.75 s | 10 s | 10 × queries |
| `loadtest-30u-allqueries.json` | `loadtest-30u` | 30 | 0.75 s | 30 s | 30 × queries |
| `loadtest-50u-allqueries.json` | `loadtest-50u` | 50 | 0.75 s | 50 s | 50 × queries |
| `loadtest-100u-allqueries.json` | `loadtest` | 100 | 0.75 s | 100 s | 100 × queries |
| `loadtest-100u-burst.json` | `loadtest-100u-burst` | 100 | 0.75 s | 3 s for all users | 100 × queries |

`loadtest prepare` names its stages after `LOADTEST_USERS` (`loadtest-100u` for 100 users); the table shows the rows of `scripts/defaults/stages-loadtest-allqueries.csv`.

Each plan holds every request of the set: the XMLA envelope of each MDX and DAX query, and the statement of each SQL query. In the requests, the catalog and the model are the variables `${CatalogName}` and `${ModelName}`, and the cache switches are `${QueryCacheFlag}`, `${UseAggregatesFlag}` and `${GenerateAggregatesFlag}`. `scripts/4-run/locustfile.py` fills them in when the run starts: the names from `config/.env` (or `--var`), the switches from `--mode`. A plan with several targets has one pair per target instead (`CatalogName_1`, `ModelName_1`, ...), and the run leaves those pairs at the plan's names unless `--var` changes them.

A sample is successful when the XMLA response has HTTP 200 and no SOAP fault, or when the SQL query returns without an error. The locustfile reads the AtScale query id from the SOAP header of each XMLA response.

The stage id is part of the thread group name in `results.csv`. The report uses it to find the matching row in the set's `stages.csv` (written by `loadtest prepare`), or else in `scripts/defaults/stages-loadtest-allqueries.csv`.

### Pacing

The default 750 ms pause is short. With queries that take several seconds, almost every user always has a query in flight, so 100 users means about 100 queries in flight. This measures the capacity of the engine and the warehouse, and you can compare it across runs and platforms.

Real users pause for several seconds between actions. With response time S and think time T, the queries in flight are about N × S / (S + T). For 100 users with S = 2 s and T = 5.5 s, that is about 27 queries in flight, not 100.

To measure what real users experience, generate a plan with think time, for example 50 users with a random pause of 3 to 8 seconds and a 20-second ramp-up:

```bash
python3 scripts/3-generate/generate-plans.py --users 50 --stage-id loadtest-50u-think --think-time 3,8 --ramp-up 20 --catalog-default SET_CATALOG_NAME --model-default SET_MODEL_NAME --out loadtest-50u-think.json
```

Add a row for the new stage id to the set's `stages.csv`, so the report finds it. Do not compare a think-time run with a capacity run: they measure different things.

Other generator options:

| Option | Effect |
|---|---|
| `--think-time 0` | No pause, maximum stress |
| `--cycles N` | Each user runs the whole query sequence N times |
| `--cycles 0` | Each user repeats the sequence until the run's `--duration` ends |
| `--ramp-up N` | Ramp-up of N seconds for all users (default: 1 second per user) |

### Diagnostics

`fetch-query-diagnostics.py` calls `GET /v1/query/monitoring` once for the run window. The endpoint has no paging, so the script asks for twice the number of queries in the run (`--max-inbound-queries` overrides this). The endpoint has no catalog or model filter. The script filters on `ATSCALE_CATALOG_ID` and `ATSCALE_MODEL_ID` after the call.

The XMLA response carries the AtScale query id in its SOAP header. The locustfile stores it in the `atscale_query_id` column of `results.csv`, and the script uses it to match each request to its AtScale record. Requests without an id (for example a SOAP fault before AtScale logged the query) are matched by time window instead, which is less exact.

The PostgreSQL wire protocol returns no AtScale query id, so SQL requests cannot be matched one by one:
- In a plan with only SQL queries, the report matches the AtScale records to the stages by time window.
- In a plan that mixes MDX or DAX with SQL, the report matches only the MDX and DAX requests, so the phase breakdown covers only those.
- In both cases, the monitoring coverage SLA counts only MDX and DAX requests. The executive summary lists the number of SQL requests.

To fetch the diagnostics alone, give the stages file of the plan you ran:

```bash
python3 scripts/5-report/fetch-query-diagnostics.py --stages-csv scripts/defaults/stages-loadtest-allqueries.csv
python3 scripts/5-report/build-report.py --stages-csv scripts/defaults/stages-loadtest-allqueries.csv
```

## Repository layout

```
config/.env.example              template for config/.env (config/.env is not committed)
queries/1-extracted/<set>/       exported or delivered query files and set.json
queries/2-converted/<set>/       XMLA requests, SQL statements and .meta.json files (step 0)
queries/3-ready/locust/<set>/    Locust plans (.json) and stages.csv (step 1)
queries/3-ready/postman/         Postman environment template and collections
scripts/1-setup/                 discover-target.py, export-queries.py
scripts/2-convert/               convert-queries.py (step 0)
scripts/3-generate/              generate-plans.py (step 1), generate-postman.py
scripts/4-run/                   run-test.py and locustfile.py (step 2)
scripts/5-report/                process-results.py (steps 3 to 5), fetch-query-diagnostics.py, build-report.py, baseline-query-volume.py, build-value-report.py
scripts/defaults/                default stage files for the manual steps; loadtest prepare writes its own from LOADTEST_USERS
scripts/lib/                     shared helpers: .env, query sets, pgwire.py (SQL client), lt_venv.py (Locust environment)
scripts/new-customer-repo.sh     creates your private copy on GitHub
scripts/loadtest.py              the loadtest command (Quick start); its modules are scripts/lib/lt_*.py
loadtest.bat, loadtest.sh        launchers for scripts/loadtest.py
requirements.txt                 Locust and its packages, pinned
examples/                        example input and output of each step (see examples/README.md)
tests/                           tests: python3 -m unittest discover -s tests (test_locust_run.py runs Locust against a local mock AtScale)
.venv/                           the Locust environment from loadtest setup (not committed)
vendor/wheels/                   optional wheel files for an offline install (not committed)
results/                         the latest run (not committed)
results-archive/                 one folder per run (not committed in this repository)
share/                           bundles from loadtest share (not committed)
engine-settings.txt              AtScale engine settings of our reference runs
docs/img/                        images for this README
deploy/airflow/                  Airflow DAGs, pod image and Kubernetes manifests (see deploy/airflow/README.md)
```

`scripts/README.md` describes each script. Each script also has `--help`.

## Disclaimer

AtScale provides this repository as sample code for testing purposes, "as is" and without warranty of any kind, express or implied, including the warranties of merchantability, fitness for a particular purpose and non-infringement. The code is not part of the AtScale product and is not covered by AtScale Support or by any service level agreement.

To the extent the law permits, AtScale is not liable for any claim, damages or other liability that comes from the use of this code, including the load it puts on your AtScale instance and your data warehouse, the warehouse costs it causes, and the handling of the credentials and query data you use with it.

You are responsible for reviewing the code before you run it, for running it only against systems you are allowed to test, and for keeping tokens, client secrets and query data safe.
