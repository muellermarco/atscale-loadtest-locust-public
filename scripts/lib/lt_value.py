"""`loadtest value` and `loadtest suite value`.

Purpose
    value: build the value report (scripts/5-report/build-value-report.py)
           from the archived runs of the set.
    suite: run every stage the value report needs, in this order, then build it:
           1. warm-up: 1 user, nocache (archived with the label warmup-nocache)
           2. noaggs at 1 and 10 users (warehouse only)
           3. nocache at 1, 10 and 50 users (aggregates, no result cache)
           4. optional (--with-cache): cache at 50 users
           It prints the query count and a warehouse estimate, and asks once.

Inputs
    The prepared stages of the set (loadtest prepare with 1, 10 and 50 in
    LOADTEST_USERS), config/.env.

Outputs
    Archived runs in results-archive/ and the value report folder.

Run
    Imported by scripts/loadtest.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import _paths
import lt_check
import lt_run
import value_runs as vr
from lt_common import ARCHIVE_DIR, UserError, confirm, env, python_cmd, rel, run, say

SUITE_USERS, SUITE_NOAGGS_USERS, CACHE_USERS = vr.SUITE_USERS, vr.SUITE_NOAGGS_USERS, vr.CACHE_USERS


@dataclass(frozen=True)
class Step:
    stage: str
    mode: str
    label: str | None = None

    @property
    def title(self) -> str:
        return f"{self.stage:>4} {self.mode:<8}" + (f" ({self.label})" if self.label else "")


def suite_steps(with_cache: bool) -> list[Step]:
    steps = [Step("1u", "nocache", "warmup-nocache")]
    steps += [Step(f"{u}u", "noaggs") for u in SUITE_NOAGGS_USERS]
    steps += [Step(f"{u}u", "nocache") for u in SUITE_USERS]
    if with_cache:
        steps.append(Step(f"{CACHE_USERS}u", "cache"))
    return steps


def build(qs: _paths.QuerySet, folders: list[str], extra: list[str] | None = None) -> None:
    run(python_cmd("5-report/build-value-report.py", "--set", qs.name, *(extra or []), *folders))


def _queries(qs: _paths.QuerySet, step: Step) -> tuple[int, int]:
    row = lt_run.find_stage(qs, step.stage)
    users = int(row["users_max"])
    return users, users * lt_run.query_count(qs.plans / row["plan_file"])


def warehouse_estimate(qs: _paths.QuerySet, noaggs_queries: int) -> str:
    """Warehouse hours of the noaggs steps, from the mean Outbound time of an earlier noaggs run of the set."""
    earlier = [m for m in vr.find_runs(ARCHIVE_DIR, qs.name) if m.mode == "noaggs" and not m.warmup]
    if not earlier:
        return "unknown: no earlier noaggs run of this set to measure from"
    per_query = vr.per_query(vr.load(sorted(earlier, key=lambda m: m.started)[-1]), "outbound")
    if not per_query:
        return "unknown: the earlier noaggs run has no AtScale diagnostics"
    hours = noaggs_queries * (sum(per_query.values()) / len(per_query)) / 3_600_000
    text = f"about {hours:.2f} warehouse hours, from an earlier noaggs run"
    price = env("VALUE_WAREHOUSE_EUR_PER_HOUR")
    if not price:
        return text
    try:
        eur = float(price)
    except ValueError:
        return text + f" (VALUE_WAREHOUSE_EUR_PER_HOUR={price!r} is not a number, so no euro figure)"
    return text + f" (about €{hours * eur:,.2f} at €{eur:g}/h)"


def plan_suite(qs: _paths.QuerySet, steps: list[Step]) -> int:
    """Print what the suite sends; return the total query count. Fails before any load if a stage is missing."""
    total = noaggs = 0
    say(f"Value suite for set {qs.name}:")
    for i, step in enumerate(steps, 1):
        users, queries = _queries(qs, step)
        total += queries
        noaggs += queries if step.mode == "noaggs" else 0
        say(f"  {i}. {step.title:<32} {users:>4} users  {queries:>7,} queries")
    say(f"Total: {total:,} queries. Sent straight to the warehouse tables (noaggs): {noaggs:,}.")
    say(f"Warehouse estimate for the noaggs steps: {warehouse_estimate(qs, noaggs)}.")
    return total


def _new_run(before: set[Path]) -> Path:
    new = sorted(set(ARCHIVE_DIR.glob("*/run-info.json")) - before, key=lambda p: p.stat().st_mtime)
    if not new:
        raise UserError("A suite step finished, but no archived run was found in results-archive/.")
    return new[-1].parent


def suite(qs: _paths.QuerySet, *, with_cache: bool, skip_check: bool, assume_yes: bool, insecure: bool,
          timeout: int | None) -> int:
    steps = suite_steps(with_cache)
    total = plan_suite(qs, steps)
    if not confirm(f"Run the value suite ({len(steps)} runs, {total:,} queries)?", assume_yes):
        raise UserError("Stopped before the suite.")
    if not skip_check:
        say("Preflight check (skip with --skip-check):")
        if not lt_check.print_results(lt_check.run_checks(qs, insecure)):
            raise UserError("The preflight check failed: no load was sent.")
    folders = []
    for i, step in enumerate(steps, 1):
        say(f"\n=== Value suite step {i} of {len(steps)}: {step.title} ===")
        before = set(ARCHIVE_DIR.glob("*/run-info.json"))
        code = lt_run.run_stage(qs, step.stage, skip_check=True, assume_yes=True, strict=False, insecure=insecure,
                                mode=step.mode, timeout=timeout, label=step.label)
        if code == lt_run.EXIT_ALL_FAILED:
            raise UserError(f"Every query of step {i} failed. The suite stopped. Fix the setup, then run it again.")
        folders.append(rel(_new_run(before)))
    say("\nAll suite runs done. Building the value report.")
    build(qs, folders)
    return 0
