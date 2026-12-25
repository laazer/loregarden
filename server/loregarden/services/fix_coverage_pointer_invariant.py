"""Invariant: every done ticket's fix-coverage references still resolve in its checkout.

The writer-side guard (`tree_fix_section.candidate_fix_section`) proves the
records a LANDING can break, at the landing that breaks them. That leaves every
other route: a hand edit on main, a force-push, a file a merge resolved away, a
landing from before the guard shipped. The census in artifact 2c89b8b9 found 5
such records on done loregarden bugs, carrying 7 broken references across four
routes, one of which (lg-work-model-2925) never resolved even at its own landed
sha.

So this reports them. It decides nothing itself: the body of every done bug's
block is handed to the checkout's own copy of `pr_fix_coverage_check.problems`,
the single authority on whether a reference resolves, and what comes back is
turned into violations. A second answer here would drift from the check, which
is the drift lg-carry-product-1384 removed for the shape rules.

Report-only. Re-pointing a record means deciding which test now proves it, which
this ticket's scope rules out; each owning ticket corrects its own record through
the repair turn its next landing or publish refusal arms.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket, Workspace
from loregarden.services.fix_coverage_check_script import load_check
from loregarden.services.fix_coverage_pointers import done_tickets_with_a_record
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.tree_fix_section import section_for
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

#: The name, for everything that is not the `Invariant(...)` call itself; see the
#: literal in the registration below and why it cannot interpolate this.
INVARIANT_NAME = "fix_coverage_pointers_resolve"

#: A title the check reads the section of whatever the title says. The section is
#: present, so `problems` reads it regardless; this only has to be a `fix:` so no
#: branch of the check depends on guessing a ticket id.
_TITLE = "fix: every done bug's fix coverage, as the reconcile pass reads it"


def _owner_of(problem: str, by_external_id: dict[str, Ticket]) -> tuple[Ticket | None, str]:
    """The ticket a `<label>: <problem>` line belongs to, and the problem itself.

    The label is the block heading `tree_fix_section._block` wrote —
    ``<external id>: <title>`` — so the owning id is what stands before the
    first colon. A line nobody can be attributed is returned with no ticket
    rather than dropped: a finding whose owner cannot be read still has to be
    reported, or the detector answers "clean" for the case it understands least.
    """
    external_id = problem.split(":", 1)[0].strip()
    return by_external_id.get(external_id), problem


def unresolved_references(
    session: Session, workspace: Workspace
) -> list[tuple[Ticket | None, str]]:
    """What the workspace's checkout says about its done tickets' recorded references.

    Every done ticket that CARRIES a record, not every done bug: a record on a
    ticket whose `work_item_type` is not BUG goes stale by the same routes, and
    a record this control plane can no longer read renders as a block with no
    answers, which the check reports rather than this module swallowing it.
    """
    root = resolve_workspace_root(workspace)
    check = load_check(root)
    if check is None:
        return []
    owners = done_tickets_with_a_record(session, workspace)
    if not owners:
        return []
    by_external_id = {owner.external_id: owner for owner in owners if owner.external_id}
    found = check.problems(_TITLE, section_for(session, owners), root)
    return [_owner_of(problem, by_external_id) for problem in found]


def _detect(session: Session) -> list[Violation]:
    """Entered when the change that broke the reference landed, which no record
    names: `entered_at` is None, so every violation reads as backlog rather than
    claiming a re-entry date the detector cannot know."""
    violations: list[Violation] = []
    for workspace in session.exec(select(Workspace)).all():
        for index, (owner, problem) in enumerate(unresolved_references(session, workspace)):
            violations.append(
                Violation(
                    subject_id=f"{owner.id if owner else workspace.id}:{index}",
                    ticket_id=owner.id if owner else None,
                    entered_at=None,
                    detail=problem,
                )
            )
    return violations


FIX_COVERAGE_POINTERS_RESOLVE = Invariant(
    # A STRING LITERAL, never `INVARIANT_NAME`: `pr_fix_coverage_check`
    # reads the registered names out of the AST and only accepts an
    # `ast.Constant`, so a name passed as a variable is invisible to the check
    # and every record naming it reads as unregistered — including this
    # ticket's own, which would refuse its own landing.
    name="fix_coverage_pointers_resolve",
    ticket="lg-carry-product-3506",
    statement=(
        "every reference a done ticket's fix-coverage record names resolves in its "
        "workspace's checkout"
    ),
    detect=_detect,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 25),
    prevented_by=(
        "server/tests/test_fix_coverage_pointers.py::"
        "test_a_candidate_breaking_any_done_records_pointer_is_refused"
    ),
    unrepaired_action=(
        "The owning ticket re-records its fix coverage with a reference that resolves "
        "(`loregarden_record_fix_coverage`). Re-pointing it for them means guessing which "
        "test now proves the fix, which no sweep can do."
    ),
)
