"""The doctor's view of stages parked on a gate that could not run.

A gate that never ran is an environment fault (`unrun_gate_park`), retried by
itself once the machine is clear (`unrun_gate_resume`). The block on the board
says so ticket by ticket; this says it for the workspace, with what each gate
reported, so a fault that keeps coming back (a tool missing from PATH, a parent
lease sized below its gate) is seen as one fault rather than as tickets that
happen to be blocked. Its own module because it reads tickets, not the machine,
and `doctor.py` registers it in its `CHECKS` table.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.models.domain import DoctorCheck, DoctorFinding, DoctorStatus, Workspace
from loregarden.services.unrun_gate_park import UnrunGatePark, parked_unrun_gates
from sqlmodel import Session

#: How many parked tickets a finding names before it summarises the rest.
_NAMED = 5

#: How much of a gate's own report a finding quotes.
_CAUSE_CHARS = 160


def _line(park: UnrunGatePark) -> str:
    cause = " ".join(park.cause.split())[:_CAUSE_CHARS] or "no report recorded"
    return (
        f"{park.ticket.external_id} at '{park.stage_key}' "
        f"({park.budget.spent}/{park.budget.limit} retries): {cause}"
    )


def _named(parks: list[UnrunGatePark]) -> str:
    more = f"; and {len(parks) - _NAMED} more" if len(parks) > _NAMED else ""
    return "; ".join(_line(park) for park in parks[:_NAMED]) + more


def check_unrun_gates(session: Session, workspace: Workspace, _repo_root: Path) -> DoctorFinding:
    """Is any stage waiting on a gate the environment would not let run?"""
    parks = parked_unrun_gates(session, workspace_id=workspace.id)
    if not parks:
        return DoctorFinding(
            check=DoctorCheck.UNRUN_GATES,
            status=DoctorStatus.PASS,
            finding="No stage is waiting on a gate that could not run.",
        )
    spent = [park for park in parks if park.budget.exhausted]
    if spent:
        return DoctorFinding(
            check=DoctorCheck.UNRUN_GATES,
            status=DoctorStatus.FAIL,
            finding=(
                f"{len(spent)} stage(s) stopped retrying a gate that could not run, out of "
                f"{len(parks)} parked: {_named(spent)}."
            ),
            remediation=(
                "Fix what the gate reported (the ticket's Timeline tab has its full output), "
                "then requeue the stage. Nothing retries these again on its own."
            ),
        )
    soonest = min(parks, key=lambda park: park.due_at)
    return DoctorFinding(
        check=DoctorCheck.UNRUN_GATES,
        status=DoctorStatus.WARN,
        finding=(
            f"{len(parks)} stage(s) are parked on a gate that could not run, each re-run by "
            f"itself with no agent run once the machine is clear (next due "
            f"{soonest.due_at:%Y-%m-%d %H:%M} UTC): {_named(parks)}."
        ),
        remediation=(
            "Nothing is required. If the same fault repeats, fix it at its source: a "
            "capacity line that never drains, or a tool missing from PATH."
        ),
    )
