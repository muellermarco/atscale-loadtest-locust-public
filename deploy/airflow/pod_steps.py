#!/usr/bin/env python3
"""Helper steps for the Airflow pod: Azure Blob sync and the review summary.

Purpose
    run.sh calls this script between the loadtest commands. It keeps the
    query sets (and their review.csv decisions) in Azure Blob Storage, so a
    fresh pod can carry review decisions over from earlier exports, and it
    uploads the results of the run.

Commands
    pull                  Download query-sets/ into queries/1-extracted/ (keeps each blob's
                          last-modified time, because the review carry-over takes the newest file).
    push-set <set>        Upload queries/1-extracted/<set>/ to query-sets/<set>/.
    review <set> <out>    Write the queries nobody has reviewed yet to <out> (CSV) and print the
                          counts. Exit code 4 when no query has keep=yes.
    push-results <run-id> Upload results-archive/*, share/*.zip and the new-queries file to runs/<run-id>/.

Inputs (environment)
    AZURE_STORAGE_ACCOUNT_URL  e.g. https://<account>.blob.core.windows.net
    AZURE_STORAGE_CONTAINER    blob container name
    Credentials come from DefaultAzureCredential (AKS workload identity in the pod).

Run
    python3 deploy/airflow/pod_steps.py <command> [args]
"""
from __future__ import annotations

import csv
import logging
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "lib"))

import lt_review  # noqa: E402

EXTRACTED_ROOT = REPO_ROOT / "queries" / "1-extracted"
ARCHIVE_ROOT = REPO_ROOT / "results-archive"
SHARE_ROOT = REPO_ROOT / "share"
SETS_PREFIX = "query-sets/"
RUNS_PREFIX = "runs/"
EXIT_NOTHING_KEPT = 4
NETWORK_TIMEOUT_SEC = 120
# Reasons lt_review writes for rows whose decision a person made earlier.
REVIEWED_REASONS = {"your earlier decision", "decision from another set"}
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")

log = logging.getLogger("pod_steps")


def _container():
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    url = os.environ.get("AZURE_STORAGE_ACCOUNT_URL", "")
    name = os.environ.get("AZURE_STORAGE_CONTAINER", "")
    if not url or not name:
        raise SystemExit("AZURE_STORAGE_ACCOUNT_URL and AZURE_STORAGE_CONTAINER must be set")
    timeouts = {"connection_timeout": NETWORK_TIMEOUT_SEC, "read_timeout": NETWORK_TIMEOUT_SEC}
    conn_str = os.environ.get("AZURE_STORAGE_CONNECTION_STRING", "")
    if conn_str:  # local tests against the Azurite emulator only; the pod uses workload identity
        service = BlobServiceClient.from_connection_string(conn_str, **timeouts)
    else:
        service = BlobServiceClient(url, credential=DefaultAzureCredential(), **timeouts)
    return service.get_container_client(name)


def _safe_local_path(root: Path, relative: str) -> Path:
    """root/relative, refusing names that leave root (CWE-22)."""
    parts = relative.split("/")
    if not parts or any(not _SAFE_SEGMENT.match(p) or p == ".." for p in parts):
        raise ValueError(f"unsafe blob name: {relative!r}")
    target = (root / relative).resolve()
    if root.resolve() not in target.parents:
        raise ValueError(f"blob name leaves {root}: {relative!r}")
    return target


def pull() -> None:
    container = _container()
    count = 0
    for blob in container.list_blobs(name_starts_with=SETS_PREFIX):
        try:
            target = _safe_local_path(EXTRACTED_ROOT, blob.name[len(SETS_PREFIX):])
        except ValueError as exc:
            log.warning("skipped: %s", exc)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as f:
            container.download_blob(blob.name, timeout=NETWORK_TIMEOUT_SEC).readinto(f)
        stamp = blob.last_modified.timestamp()
        os.utime(target, (stamp, stamp))
        count += 1
    log.info("pulled %d files from %s", count, SETS_PREFIX)


def _upload_tree(container, local_root: Path, prefix: str) -> int:
    count = 0
    for path in sorted(p for p in local_root.rglob("*") if p.is_file() and not p.name.startswith(".")):
        name = prefix + path.relative_to(local_root).as_posix()
        with path.open("rb") as f:
            container.upload_blob(name, f, overwrite=True, timeout=NETWORK_TIMEOUT_SEC)
        count += 1
    return count


def push_set(set_name: str) -> None:
    local = _safe_local_path(EXTRACTED_ROOT, set_name)
    if not local.is_dir():
        raise SystemExit(f"query set folder missing: {local}")
    count = _upload_tree(_container(), local, f"{SETS_PREFIX}{set_name}/")
    log.info("pushed %d files of set %s", count, set_name)


def review(set_name: str, out_file: str) -> int:
    path = _safe_local_path(EXTRACTED_ROOT, set_name) / lt_review.FILE_NAME
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    kept = [r for r in rows if r.get("keep", "").strip().lower() == "yes"]
    new = [r for r in rows if r.get("reason", "") not in REVIEWED_REASONS]
    out = Path(out_file)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=lt_review.COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(new)
    log.info("set %s: %d queries, %d keep=yes, %d not reviewed yet (%d of those run)",
             set_name, len(rows), len(kept), len(new), sum(r in kept for r in new))
    for r in new:
        if r in kept:
            log.info("  not reviewed, runs: %s %s %s", r.get("id"), r.get("language"), r.get("model"))
    if not kept:
        log.error("no query has keep=yes: nothing to test")
        return EXIT_NOTHING_KEPT
    return 0


def push_results(run_id: str, extra_files: list[str]) -> None:
    safe_id = re.sub(r"[^A-Za-z0-9_.\-]", "_", run_id)
    prefix = f"{RUNS_PREFIX}{safe_id}/"
    container = _container()
    count = 0
    if ARCHIVE_ROOT.is_dir():
        count += _upload_tree(container, ARCHIVE_ROOT, prefix + "results-archive/")
    for path in [*SHARE_ROOT.glob("*.zip"), *(Path(p) for p in extra_files)]:
        if path.is_file():
            with path.open("rb") as f:
                container.upload_blob(prefix + path.name, f, overwrite=True, timeout=NETWORK_TIMEOUT_SEC)
            count += 1
    log.info("pushed %d result files to %s", count, prefix)


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s pod_steps %(levelname)s %(message)s")
    logging.getLogger("azure").setLevel(logging.WARNING)  # the SDK logs every HTTP request at INFO
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "pull" and not args:
        pull()
    elif cmd == "push-set" and len(args) == 1:
        push_set(args[0])
    elif cmd == "review" and len(args) == 2:
        return review(args[0], args[1])
    elif cmd == "push-results" and args:
        push_results(args[0], args[1:])
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
