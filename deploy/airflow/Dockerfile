# Image for the Airflow load test pod: this repository, Locust in .venv, and
# the Azure Blob packages for deploy/airflow/pod_steps.py.
# Build from the repository root:
#   docker build -f deploy/airflow/Dockerfile -t <registry>/atscale-loadtest:<tag> .
# Deploy/airflow/Dockerfile.dockerignore keeps config/.env, query sets and
# results out of the image (needs BuildKit, the default since Docker 23).
FROM python:3.12.16-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LT_IN_POD=1

RUN groupadd --gid 10001 loadtest && useradd --uid 10001 --gid 10001 --create-home loadtest
WORKDIR /app
RUN chown loadtest:loadtest /app

COPY deploy/airflow/requirements-pod.txt /tmp/requirements-pod.txt
RUN pip install --no-cache-dir -r /tmp/requirements-pod.txt && rm /tmp/requirements-pod.txt

COPY --chown=loadtest:loadtest . /app
USER loadtest
# Locust 2.48.0 and its pinned packages into /app/.venv (scripts/lib/lt_venv.py).
RUN python3 scripts/loadtest.py setup

ENTRYPOINT ["/app/deploy/airflow/run.sh"]
CMD ["smoke"]
