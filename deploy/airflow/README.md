# Run the load test from Airflow

This folder runs the load test from Apache Airflow, on Kubernetes (AKS). It has two DAGs:

| DAG | Schedule | What it does |
|---|---|---|
| `atscale_loadtest_smoke` | Daily, 06:00 Europe/Zurich | Exports the query log of the last 7 days into a new query set. Then 1 user sends every kept query once |
| `atscale_loadtest_load` | Manual trigger | The same export. Then it runs the stages in the `stages` param (default `10u,50u`), one after the other |

Each DAG run starts one pod with [run.sh](run.sh). The pod does the same steps as the `loadtest` commands in the main [README](../../README.md):

```mermaid
---
title: Airflow load test pod (ISO 5807 flowchart)
---
flowchart LR
    S([Start]) --> P[Pull query sets<br/>from Blob]
    P --> C[loadtest check]
    C --> E[loadtest export]
    E --> U[Push query set<br/>to Blob]
    U --> R{Any query<br/>keep=yes?}
    R -- No --> X([End: exit 4])
    R -- Yes --> G[loadtest prepare]
    G --> M{Mode?}
    M -- smoke --> SM[loadtest smoke --strict]
    M -- load --> LD[loadtest run each stage --strict]
    SM --> Z[Share and push<br/>results to Blob]
    LD --> Z
    Z --> F([End])
```

When a step fails, the pod still uploads what it has. If a result goal is missed, the task fails with exit code 3. In the load DAG, the pod runs every stage first and then fails with the first non-zero exit code.

## How the review works without a person

Every DAG run makes a new query set (`airflow-smoke-<UTC time>` or `airflow-load-<UTC time>`). Nobody edits `review.csv` in the pod. Instead:

- `loadtest export` pre-marks queries from the AtScale MCP server, `LIMIT 1` probes and single executions as `keep=no`.
- Decisions from earlier query sets carry over, matched by query id, catalog and model. The pod pulls all earlier sets from `query-sets/` in the blob container first.
- New queries that nobody has reviewed yet run by default. The pod lists them in its log and in `new-queries-<set>.csv` in the run folder.

To change decisions, download `query-sets/<set>/review.csv`, set `keep` to `no` where needed, and upload it again. The next DAG run uses the newest decision for each query.

## What goes where

| Item | Location |
|---|---|
| Tokens and passwords | Kubernetes Secret `atscale-loadtest`, as env vars ([k8s/secret.example.yaml](k8s/secret.example.yaml)) |
| Host, model, goals, export window, stages, image | DAG params (trigger form). Defaults in [dags/atscale_loadtest.py](dags/atscale_loadtest.py) |
| Namespace, schedule, timeouts, CPU and memory | Constants at the top of the DAG file. Airflow cannot template them |
| Query sets with review decisions | Blob: `query-sets/<set>/` |
| Archived runs, the anonymized share ZIP, `new-queries-<set>.csv` | Blob: `runs/<dag id>__<run id>/` |

The pod does not use `config/.env`. `run.sh` writes an empty one, so the example values of `config/.env.example` never apply. For this reason `run.sh` only starts when `LT_IN_POD=1`, which the image sets.

The query sets in the blob container hold statement text from the models. Keep the container private, as you keep your copy of this repository private.

## Requirements

| Component | Version |
|---|---|
| Apache Airflow | 2.11 or later, or 3.x. The DAG file loads on both |
| `apache-airflow-providers-cncf-kubernetes` | 10.5 or later. Tested: 10.5.0 (in the Airflow 2.11.0 image) and the current release on Airflow 3.1.8 |
| Kubernetes | AKS with workload identity enabled |
| Azure Storage | One blob container |
| Network | The pod reaches `ATSCALE_API_BASE`, the XMLA endpoint and, for SQL queries, the PostgreSQL wire protocol endpoint |

Open-source Airflow 2 reached end of life on 22 April 2026. The DAG file avoids Airflow 2-only features, so it needs no change after an upgrade to Airflow 3.

## Set up

Do steps 1 to 4 once per AtScale instance. An Azure administrator usually does step 2.

1. Build the image from the repository root, with a fixed tag:

   ```bash
   docker build -f deploy/airflow/Dockerfile -t <registry>/atscale-loadtest:<tag> .
   docker push <registry>/atscale-loadtest:<tag>
   ```

   Result: an image with Locust 2.48.0 in `/app/.venv`. `Dockerfile.dockerignore` keeps `config/.env`, query sets and results out of it.
2. Create a user-assigned managed identity. Give it `Storage Blob Data Contributor` on the blob container. Add a federated credential for `system:serviceaccount:atscale-loadtest:loadtest-runner`.
3. In [k8s/namespace-and-serviceaccount.yaml](k8s/namespace-and-serviceaccount.yaml), replace `<managed-identity-client-id>`, `<airflow-worker-sa>` and `<airflow-namespace>`. Then apply it:

   ```bash
   kubectl apply -f deploy/airflow/k8s/namespace-and-serviceaccount.yaml
   ```

4. Create the Secret from the command line. Do not commit a filled YAML file:

   ```bash
   kubectl -n atscale-loadtest create secret generic atscale-loadtest \
     --from-literal=ATSCALE_API_TOKEN='<token>' \
     --from-literal=XMLA_ENDPOINT='https://<host>/engine/xmla/<token>' \
     --from-literal=ATSCALE_ENGINE_USER='<user with queries_view only>' \
     --from-literal=ATSCALE_ENGINE_CRED='<keycloak client secret>'
   ```

   Add `SQL_USER` and `SQL_PAT` when the query sets have SQL queries.
5. Copy [dags/atscale_loadtest.py](dags/atscale_loadtest.py) to your DAGs folder.
6. In the DAG file, set the defaults of `image`, `atscale_api_base`, `atscale_table`, `azure_storage_account_url` and `azure_storage_container`.
7. Trigger `atscale_loadtest_smoke` once by hand.

   Result: the task succeeds, and `runs/atscale_loadtest_smoke__<run id>/` holds the archived run.

If the pod stays `Pending`, examine the namespace events with `kubectl -n atscale-loadtest get events`.

## Run a load test

Before you start 50 or more users, tell the owner of the AtScale instance and the data warehouse.

1. In Airflow, open `atscale_loadtest_load` and select `Trigger DAG w/ config`.
2. Set `stages`, for example `10u,50u,100b`.
3. Trigger the run.

   Result: one archived run per stage in `runs/atscale_loadtest_load__<run id>/results-archive/`.

The pod has a 6-hour limit. For longer runs, raise `LOAD_TIMEOUT` in the DAG file.

## Test the image locally

`pod_steps.py` uses `AZURE_STORAGE_CONNECTION_STRING` when it is set. Use this only with the Azurite emulator (`mcr.microsoft.com/azure-storage/azurite`). The pod on AKS leaves it empty and uses workload identity.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | All steps passed and all goals were met |
| 1 | A step failed (check, export, prepare, upload). The task log names the step |
| 2 | Every query of a stage failed |
| 3 | A result goal was missed (`--strict`) |
| 4 | No query has `keep=yes` after the export |

The tasks have `retries=0`: a retry would send the load a second time.
