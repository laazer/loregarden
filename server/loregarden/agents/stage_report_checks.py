"""The stage-report `Stop` hook's code checks: a pass waits for the checks that judge it.

The commit hook and the stage's transition gate both ran only once the agent had
reported and its process had exited, so what either refused cost another whole run.
In the 30 days to 2026-12-30 a gate failure re-ran its own stage 61 times and the
commit hook turned back more than 40 passes, although the prompt had listed both
(`finish_checks_context`). The hook runs the same two while the turn is open, so the
agent fixes what they report with everything it already knows.

Every check runs, not only up to the first failure: one refusal names them all.

What cannot be settled here is left to the gate, which still runs: a check that
could not run or timed out, a failure in files this ticket does not own
(`gate_attribution`), and whatever `BUDGET_SECONDS` leaves unrun.

The database is read first and closed before any check runs: they take minutes,
and an open read holds back the live database's checkpointing.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path

from loregarden.agents.cli_hook_settings import STAGE_REPORT_HOOK_TIMEOUT_SECONDS
from loregarden.agents.finish_checks_context import (
    CODE_WRITING_AGENTS,
    HOOK_COMMAND,
    GateCheck,
    stage_gate_checks,
)
from loregarden.agents.stage_report_criteria import THEN, ledger
from loregarden.core.terminal_text import strip_ansi
from loregarden.models.domain import GateFaultAttribution
from loregarden.services.gates.gate_attribution import partition_gate_output
from loregarden.services.gates.gate_runner import GateRunResult, run_check_in_turn
from loregarden.services.orchestration_profile import ProfileUnreadableError
from loregarden.services.recorded_paths import all_recorded_paths
from loregarden.services.runs.run_worktree_commit import orchestrator_commits_stage_end
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.worktree_snapshot import read_tree

#: Under the hook's own timeout: Claude Code lets the stop through past that, and
#: what already failed by then would never reach the agent.
BUDGET_SECONDS = STAGE_REPORT_HOOK_TIMEOUT_SECONDS - 60

#: How much of each failing check's output the agent is shown, from the end.
OUTPUT_CHARS = 3000

STAGE_ALL = "git add -A"


@dataclass(frozen=True)
class _Plan:
    """What to run on the run's tree, read from the ledger in one go."""

    root: Path
    commit_hook: bool
    gate: list[GateCheck]
    ticket_paths: frozenset[str]


def _plan(db_path: Path, run_id: str) -> _Plan | None:
    with ledger(db_path, run_id) as (session, run, ticket):
        workspace = workspace_for_ticket(session, ticket)
        if run.agent_id not in CODE_WRITING_AGENTS or workspace is None:
            return None
        root = resolve_ticket_root(session, ticket, workspace)
        _, stages = resolve_ticket_stages(session, ticket)
        try:
            gate = stage_gate_checks(session, ticket, workspace, root, run, stages)
        except ProfileUnreadableError as exc:
            _skipped(f"the stage gate was not run: {exc}")
            gate = []
        dirty = read_tree(root).dirty_paths or frozenset()
        return _Plan(
            root=root,
            # Only where the stage's work will be committed, which is also only in a
            # worktree of the ticket's own: staging everything in a shared checkout
            # would stage other people's work.
            commit_hook=bool(dirty) and orchestrator_commits_stage_end(session, ticket),
            gate=gate,
            # This run's own paths are recorded once it ends, so its edits are read
            # from the tree.
            ticket_paths=frozenset(all_recorded_paths(session, ticket)) | dirty,
        )


def _skipped(why: str) -> None:
    print(f"stage-report stop hook: {why}", file=sys.stderr)


def _output(result: GateRunResult) -> str:
    said = [result.stdout, result.stderr] if result.stdout or result.stderr else [result.message]
    return strip_ansi("\n".join(part for part in said if part)).strip()


def _failures(plan: _Plan) -> list[tuple[str, str]]:
    """Each check that failed on this ticket's work, with what it said."""
    deadline = time.monotonic() + BUDGET_SECONDS
    failed: list[tuple[str, str]] = []

    def run(check: GateCheck) -> GateRunResult | None:
        left = int(deadline - time.monotonic())
        if left <= 0:
            _skipped(f"out of time; not run: {check.command}")
            return None
        result = run_check_in_turn(check.command, plan.root, timeout=min(check.timeout, left))
        if not result.ok and result.outcome is not None and result.outcome.reached_no_verdict:
            _skipped(f"no verdict ({result.outcome.value}): {check.command}: {result.message}")
            return None
        return None if result.ok else result

    for check in plan.gate:
        result = run(check)
        if result is None:
            continue
        said = _output(result)
        partition = partition_gate_output(gate_output=said, ticket_paths=set(plan.ticket_paths))
        if partition.attribution is GateFaultAttribution.FOREIGN:
            _skipped(f"failed on files that are not this ticket's: {check.command}")
            continue
        failed.append((check.command, said))

    if plan.commit_hook:
        staged = run(GateCheck(STAGE_ALL, BUDGET_SECONDS))
        hook = staged or run(GateCheck(HOOK_COMMAND, BUDGET_SECONDS))
        if hook is not None:
            command = STAGE_ALL if staged else f"{STAGE_ALL} && {HOOK_COMMAND}"
            failed.append((command, _output(hook)))
    return failed


def failing_checks_refusal(db_path: Path, run_id: str) -> str | None:
    """Why run ``run_id``'s pass cannot end the turn, or None when it can."""
    plan = _plan(db_path, run_id)
    failed = _failures(plan) if plan is not None else []
    if not failed:
        return None
    blocks = "\n\n".join(
        f"`{command}` failed:\n```\n{said[-OUTPUT_CHARS:]}\n```" for command, said in failed
    )
    return (
        f"Your pass cannot stand yet: {len(failed)} of the checks that judge this stage's work "
        f"failed on it.\n\n{blocks}\n\nFix the cause of each. Never skip, silence or loosen a "
        f"check. If one is not yours to fix, report `blocked` and say why. Then {THEN}."
    )
