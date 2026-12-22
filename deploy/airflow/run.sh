#!/usr/bin/env bash
# Entry point of the Airflow load test pod.
#
# Purpose: export a fresh query set from the AtScale query log, then run the
#   smoke test (1 user) or the load stages, and upload everything to Azure Blob.
# Inputs: argument 1 is "smoke" or "load"; settings come from env vars
#   (see deploy/airflow/README.md). Secrets come from the Kubernetes Secret.
# Outputs: query-sets/<set>/ and runs/<run id>/ in the blob container.
# Exit code: 0 when every step passed and every goal was met; else the first
#   non-zero code (3 = goal missed, 2 = all queries failed, 4 = nothing kept).
# Run: deploy/airflow/run.sh smoke|load
set -euo pipefail

MODE="${1:-}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

LOADTEST=(python3 scripts/loadtest.py)
STEPS=(python3 deploy/airflow/pod_steps.py)

log() { printf '%s run.sh %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
die() { log "ERROR: $*"; exit 1; }

case "$MODE" in smoke|load) ;; *) die "usage: run.sh smoke|load" ;; esac
# This script empties config/.env: run it only in the image (Dockerfile sets LT_IN_POD=1).
[[ "${LT_IN_POD:-}" == "1" ]] || die "run.sh runs only in the load test image (LT_IN_POD=1); it would empty config/.env"
for var in ATSCALE_API_BASE ATSCALE_API_TOKEN XMLA_ENDPOINT ATSCALE_TABLE \
           AZURE_STORAGE_ACCOUNT_URL AZURE_STORAGE_CONTAINER; do
  [[ -n "${!var:-}" ]] || die "env var $var is empty"
  [[ "${!var}" != *"<"*">"* ]] || die "env var $var still has a <placeholder>: set it in the DAG params or the Secret"
done
if [[ "$MODE" == "load" && -z "${LT_STAGES:-}" ]]; then
  die "LT_STAGES is empty (e.g. 10u,50u)"
fi

RUN_ID="${LT_RUN_ID:-manual-$(date -u +%Y%m%dT%H%M%SZ)}"
SET_NAME="airflow-${MODE}-$(date -u +%Y%m%dT%H%M%SZ)"
NEW_QUERIES="$ROOT/share/new-queries-${SET_NAME}.csv"
EXPORT_DAYS="${LT_EXPORT_DAYS:-7}"
TIMEOUT_ARGS=()
[[ -n "${LT_QUERY_TIMEOUT:-}" ]] && TIMEOUT_ARGS=(--timeout "$LT_QUERY_TIMEOUT")

# An empty config/.env: settings come only from env vars, never from the
# example values in config/.env.example. loadtest export adds QUERY_SET here.
: > config/.env
chmod 600 config/.env

RC=0
EXPORTED=0
finish() {
  local status=$?
  [[ $RC -eq 0 ]] && RC=$status
  set +e
  if [[ $EXPORTED -eq 1 ]]; then
    "${LOADTEST[@]}" share --set "$SET_NAME" --anonymize || log "WARN: share failed"
  fi
  "${STEPS[@]}" push-results "$RUN_ID" "$NEW_QUERIES" || { log "ERROR: upload of results failed"; [[ $RC -eq 0 ]] && RC=1; }
  log "finished with exit code $RC"
  exit "$RC"
}
trap finish EXIT

log "mode=$MODE set=$SET_NAME run=$RUN_ID export_days=$EXPORT_DAYS"
"${STEPS[@]}" pull
"${LOADTEST[@]}" check
"${LOADTEST[@]}" export --name "$SET_NAME" --days "$EXPORT_DAYS"
EXPORTED=1
"${STEPS[@]}" push-set "$SET_NAME"
"${STEPS[@]}" review "$SET_NAME" "$NEW_QUERIES"

if [[ "$MODE" == "smoke" ]]; then
  "${LOADTEST[@]}" prepare --set "$SET_NAME" --users 1
  "${LOADTEST[@]}" smoke --set "$SET_NAME" --skip-check --strict "${TIMEOUT_ARGS[@]}"
  exit 0
fi

# Load: stage names (10u, 100b) -> prepare users (10, 100b).
IFS=',' read -r -a STAGES <<< "${LT_STAGES// /}"
USERS="1"
for stage in "${STAGES[@]}"; do
  [[ "$stage" =~ ^[0-9]+[ub]$ ]] || die "invalid stage '$stage' (use e.g. 10u or 100b)"
  USERS+=",${stage%u}"
done
"${LOADTEST[@]}" prepare --set "$SET_NAME" --users "$USERS"

# Run every stage, even after a failed one, then fail with the first error.
for stage in "${STAGES[@]}"; do
  log "stage $stage"
  set +e
  "${LOADTEST[@]}" run "$stage" --set "$SET_NAME" --skip-check --yes --strict "${TIMEOUT_ARGS[@]}"
  code=$?
  set -e
  log "stage $stage exit code $code"
  if [[ $code -ne 0 && $RC -eq 0 ]]; then RC=$code; fi
done
exit "$RC"
