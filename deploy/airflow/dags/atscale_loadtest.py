"""Airflow DAGs for the AtScale load test: a daily smoke test and a manual load test.

Purpose
    atscale_loadtest_smoke  daily: export the query log of the last days into a fresh
                            query set, then send every kept query once with 1 user.
    atscale_loadtest_load   manual trigger: the same export, then the stages in the
                            `stages` param (e.g. 10u,50u), one after the other.
    Both start one pod with deploy/airflow/run.sh (image: deploy/airflow/Dockerfile).
    A missed result goal fails the task (loadtest --strict, exit code 3).

Inputs
    DAG params (trigger form): target model, export window, goals, stages, image.
    Kubernetes Secret SECRET_NAME in NAMESPACE: tokens and passwords as env vars.
    Service account SERVICE_ACCOUNT with AKS workload identity on the blob container.

Outputs
    Azure Blob: query-sets/<set>/ (export and review.csv) and runs/<dag>__<run id>/
    (archived runs, the anonymized share ZIP, new-queries-<set>.csv).

Run
    Copy this file to your DAGs folder and edit the settings below.
    Needs apache-airflow-providers-cncf-kubernetes 10.5 or later.
    Loads on Airflow 2.11 and 3.x.
"""
from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
from airflow.providers.cncf.kubernetes.secret import Secret
from kubernetes.client import models as k8s

try:  # Airflow 3
    from airflow.sdk import DAG, Param
except ImportError:  # Airflow 2.x
    from airflow import DAG
    from airflow.models.param import Param

# ---------------------------------------------------------------- settings
NAMESPACE = "atscale-loadtest"
SERVICE_ACCOUNT = "loadtest-runner"
SECRET_NAME = "atscale-loadtest"
TIMEZONE = "Europe/Zurich"
SMOKE_SCHEDULE = "0 6 * * *"
SMOKE_TIMEOUT = timedelta(hours=1)
LOAD_TIMEOUT = timedelta(hours=6)
RESOURCES = k8s.V1ResourceRequirements(
    requests={"cpu": "1", "memory": "1Gi"},
    limits={"cpu": "2", "memory": "2Gi"},
)


# Defaults of the trigger form. Not secret: tokens go in the Kubernetes Secret.
def common_params() -> dict:
    """Fresh Param objects for each DAG."""
    return {
        "image": Param("<registry>/atscale-loadtest:<tag>", type="string",
                       description="Image built from deploy/airflow/Dockerfile, with a fixed tag"),
        "atscale_api_base": Param("https://your.atscale.com", type="string"),
        "atscale_schema": Param("", type="string", description="Catalog name (one model only)"),
        "atscale_table": Param("<model name>", type="string", minLength=1,
                               description="Model name, or a comma list of catalog/model"),
        "atscale_model_label": Param("", type="string"),
        "sql_endpoint": Param("", type="string",
                              description="jdbc:postgresql://host:15432/atscale_catalogs, only for SQL queries"),
        "azure_storage_account_url": Param("https://<account>.blob.core.windows.net", type="string"),
        "azure_storage_container": Param("atscale-loadtest", type="string"),
        "export_days": Param(7, type="number", minimum=0.1, maximum=90, description="Days of query log to export"),
        "goals": Param("p95<=5s, errors<=1%", type="string", description="LOADTEST_GOALS"),
        "think_sec": Param("", type="string", description="LOADTEST_THINK_SEC, empty: 0.75"),
        "ramp_sec_per_user": Param("", type="string", description="LOADTEST_RAMP_SEC_PER_USER, empty: 1"),
        "query_timeout_sec": Param("", type="string", description="Seconds per query, empty: 300"),
    }


ENV_VARS = {
    "ATSCALE_API_BASE": "{{ params.atscale_api_base }}",
    "ATSCALE_SCHEMA": "{{ params.atscale_schema }}",
    "ATSCALE_TABLE": "{{ params.atscale_table }}",
    "ATSCALE_MODEL_LABEL": "{{ params.atscale_model_label }}",
    "SQL_ENDPOINT": "{{ params.sql_endpoint }}",
    "AZURE_STORAGE_ACCOUNT_URL": "{{ params.azure_storage_account_url }}",
    "AZURE_STORAGE_CONTAINER": "{{ params.azure_storage_container }}",
    "LT_EXPORT_DAYS": "{{ params.export_days }}",
    "LOADTEST_GOALS": "{{ params.goals }}",
    "LOADTEST_THINK_SEC": "{{ params.think_sec }}",
    "LOADTEST_RAMP_SEC_PER_USER": "{{ params.ramp_sec_per_user }}",
    "LT_QUERY_TIMEOUT": "{{ params.query_timeout_sec }}",
    "LT_RUN_ID": "{{ dag.dag_id }}__{{ run_id }}",
}


def loadtest_pod(mode: str, timeout: timedelta, extra_env: dict[str, str] | None = None) -> KubernetesPodOperator:
    """One pod that runs deploy/airflow/run.sh <mode>."""
    return KubernetesPodOperator(
        task_id=f"loadtest_{mode}",
        name=f"atscale-loadtest-{mode}",
        namespace=NAMESPACE,
        service_account_name=SERVICE_ACCOUNT,
        labels={"azure.workload.identity/use": "true", "app": "atscale-loadtest"},
        image="{{ params.image }}",
        image_pull_policy="IfNotPresent",
        arguments=[mode],
        env_vars={**ENV_VARS, **(extra_env or {})},
        secrets=[Secret(deploy_type="env", deploy_target=None, secret=SECRET_NAME)],
        container_resources=RESOURCES,
        execution_timeout=timeout,
        startup_timeout_seconds=600,
        get_logs=True,
        on_finish_action="delete_pod",
        retries=0,  # a retry would send the load a second time
    )


with DAG(
    dag_id="atscale_loadtest_smoke",
    description="Daily: fresh query export, every kept query once with 1 user",
    schedule=SMOKE_SCHEDULE,
    start_date=pendulum.datetime(2026, 12, 1, tz=TIMEZONE),
    catchup=False,
    max_active_runs=1,
    params=common_params(),
    tags=["atscale", "loadtest"],
):
    loadtest_pod("smoke", SMOKE_TIMEOUT)

with DAG(
    dag_id="atscale_loadtest_load",
    description="Manual: fresh query export, then the load stages one after the other",
    schedule=None,
    start_date=pendulum.datetime(2026, 12, 1, tz=TIMEZONE),
    catchup=False,
    max_active_runs=1,
    params={
        **common_params(),
        "stages": Param("10u,50u", type="string", pattern=r"^\s*\d+[ub](\s*,\s*\d+[ub])*\s*$",
                        description="Stages to run in order, e.g. 10u,50u,100b"),
    },
    tags=["atscale", "loadtest"],
):
    loadtest_pod("load", LOAD_TIMEOUT, {"LT_STAGES": "{{ params.stages }}"})
