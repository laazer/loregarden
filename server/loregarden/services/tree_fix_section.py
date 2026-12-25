"""The "Fix coverage" section of a tree's PR, assembled from its bug tickets' records.

A tree's PR is titled `<external_id>: <title>`, never `fix:`, so the "PR fix
coverage" check only reads its section when the section is there. This puts it
there whenever the publish carries a bug ticket, one `####` block per ticket,
so the check sees each bug's answers (`services.fix_coverage`) and proves the
invariant and the prevention test they name exist in the merged tree.

A bug with no record gets a block naming the tool and no answers, which the
check fails. That is deliberate: "this fix leaves no state behind" is a claim
only the ticket can make, never a waiver written here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Ticket, Workspace
from loregarden.services.fix_coverage import RECORD_TOOL, latest_fix_coverage, needs_fix_coverage
from loregarden.services.fix_coverage_pointers import (
    RecordUnreadable,
    done_bugs,
    records_naming,
    tickets_of,
)
from loregarden.services.hierarchy_service import descendants_by_root
from sqlmodel import Session

SECTION_HEADING = "## Fix coverage"


def _one_line(text: str) -> str:
    """``text`` with every run of whitespace flattened to one space.

    A heading is one line. A title carrying a newline would render a `####`
    heading of its own inside this block, and the check reports its findings
    under the id that heading names — which `publish_refusal.arm_record_turns`
    then REOPENS and dispatches a repair agent at. A record's own four answers
    are already validated one-line (`FixCoverage._as_the_check_reads_them`);
    the title is free text nothing stripped, so it is stripped here, at the
    renderer, where the heading is made.
    """
    return " ".join(text.split())


def _block(session: Session, ticket: Ticket) -> list[str]:
    label = _one_line(ticket.external_id or ticket.id[:8])
    head = [f"#### {label}: {_one_line(ticket.title)}", ""]
    try:
        coverage = latest_fix_coverage(session, ticket)
    except ValueError as exc:
        return [*head, f"_{exc} Record it again with `{RECORD_TOOL}` for `{label}`._", ""]
    if coverage is None:
        return [
            *head,
            f"_No fix coverage recorded. Record it with `{RECORD_TOOL}` for `{label}`; "
            "the next publish fills this in._",
            "",
        ]
    return [*head, *coverage.lines, ""]


def section_for(session: Session, bugs: Sequence[Ticket]) -> str:
    """The "Fix coverage" section for ``bugs``, one `####` block each; "" for none.

    The one assembler every reader of a set of records goes through — the tree's
    PR, a candidate's widened body, and the `fix_coverage_pointers_resolve`
    invariant — so what the check is handed has one shape.
    """
    if not bugs:
        return ""
    lines = ["", SECTION_HEADING, ""]
    for bug in bugs:
        lines += _block(session, bug)
    return "\n".join(lines)


def tree_fix_section(session: Session, root: Ticket, *, branch: str) -> str:
    """The section for the bug tickets landed on ``branch`` under ``root``; "" for none.

    The root counts when it is a bug itself: its own commits are on the branch.
    """
    landed = [
        ticket
        for ticket in descendants_by_root(session, [root.id])[root.id]
        if ticket.landed_branch == branch and ticket.landed_sha
    ]
    bugs = [ticket for ticket in [root, *landed] if needs_fix_coverage(ticket)]
    if not bugs:
        return ""
    lines = [
        "",
        SECTION_HEADING,
        "",
        f"_Assembled by Loregarden from the fix coverage each bug recorded (`{RECORD_TOOL}`)._",
        "",
    ]
    for ticket in bugs:
        lines += _block(session, ticket)
    return "\n".join(lines)


def ticket_fix_section(session: Session, ticket: Ticket) -> str:
    """The section for ``ticket`` alone, as its landing proves it; "" for a non-bug.

    The same block the tree's PR will carry for it, so a landing proves the
    answers the PR check will read, against the tree that lands them, while the
    ticket's own repair turn can still fix them.
    """
    if not needs_fix_coverage(ticket):
        return ""
    return "\n".join(["", SECTION_HEADING, "", *_block(session, ticket)])


@dataclass(frozen=True)
class CandidateSection:
    """The fix-coverage body a candidate must prove, or why it could not be assembled.

    ``refusal`` is never silently an empty body. A candidate whose changed-file
    list cannot be read must REFUSE: shrinking the body to the landing ticket's
    own block — which, for a non-bug, is nothing at all — leaves a guard that
    examined nothing reporting a pass, which is the very defect this assembler
    exists to close (lg-carry-product-3506).
    """

    body: str
    refusal: str = ""


def candidate_fix_section(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    tree: Path,
    base_sha: str,
) -> CandidateSection:
    """The section ``ticket``'s landing proves: its own block, plus the records it can break.

    A reference is proved at its owner's landing and never again, so a later
    candidate that renames, moves, deletes, skips or de-registers what one names
    leaves a done ticket's record pointing at nothing. The set a candidate can
    break is computable from its own diff — a break necessarily touches the file
    the reference names, or the invariant registry — so the body grows by the
    affected blocks and by nothing else: proving every done bug's record at every
    landing is a full-repo scan per landing, and correct for about a week.

    ``tree`` is the candidate's own checkout and ``base_sha`` the tip it merges
    onto, so the diff is exactly what this landing adds.
    """
    # Imported here, not at module scope: `loregarden.services.symbol_map`'s
    # package `__init__` reaches `OrchestrationService` through
    # `symbol_map.contents` -> `invariants` -> `monitor_escalation`, and this
    # module is imported by `land_verification`, which that closure imports back.
    # The submodule object is the same one a test monkeypatches.
    from loregarden.services.symbol_map import sources

    delta = sources.changed_paths(tree, base_sha)
    if delta.outcome is not sources.ChangedPathsOutcome.OK:
        return CandidateSection(
            body="",
            refusal=(
                f"could not read which files this candidate changes ({delta.outcome.value}), so "
                "the done tickets' fix-coverage records it may break were not proved"
            ),
        )
    try:
        affected = records_naming(session, workspace, delta.changed | delta.deleted, root=tree)
    except RecordUnreadable as exc:
        return CandidateSection(
            body="",
            refusal=f"could not read a done ticket's recorded fix coverage: {exc}",
        )
    owners = [owner for owner in tickets_of(session, affected) if owner.id != ticket.id]
    bugs = ([ticket] if needs_fix_coverage(ticket) else []) + owners
    return CandidateSection(body=section_for(session, bugs))


def records_body(session: Session, workspace: Workspace) -> str:
    """Every done bug's recorded answers in this workspace, as one digestible text.

    NOT a body anything proves: it is what `land_verification.current_inputs`
    and `land_verifier` both read so a refusal's digest moves when any record a
    candidate could have been refused on is corrected, and does not move
    otherwise. The candidate-narrowed body above cannot serve that purpose —
    `current_inputs` is read with no candidate in hand, and a digest the two
    sites compute differently makes every refusal clear itself on the next read
    (lg-carry-product-831's shape, and this ticket's third ranked risk).
    """
    return section_for(session, done_bugs(session, workspace))
