"""Which done bugs' fix-coverage references name the paths a candidate changes.

One question, one answer (lg-carry-product-3506). A bug's record names two
kinds of reference that must keep resolving against the checkout — Prevention
(a pytest or jest test) and Re-entry (a registered invariant) — and both are
proved exactly once, at the owning ticket's own landing. A later landing that
renames, moves, deletes, skips or de-registers what one of them names leaves a
done ticket's record pointing at nothing, and until this module existed the
only thing that noticed was a tree publish that could not say whose record it
was.

So a landing proves the records it can break, and this answers *which* those
are: the done bugs in the workspace whose latest record names a path in the
candidate's changed-file list.

What this module deliberately does NOT do is decide whether a reference
resolves. `.github/scripts/pr_fix_coverage_check.py` is the single authority on
that, and a second answer here would drift from it exactly as the shape rules
drifted before lg-carry-product-1384 folded them into one parser. It reads
records, extracts the paths they name, and hands the question on.

The one thing it does read the checkout for is the same rule: which files a
Re-entry reference is broken by. That answer is the check's own
(`invariant_source_paths`), not an approximation of it — approximating it from
the module name is what left 38 of 94 registry-imported modules a route a
landing could break a reference through unrefused.

Scope, which is the thing most easily got wrong (the census in artifact
2c89b8b9 measured it): **done bugs of one workspace**. 17 records repo-wide did
not resolve against main; only 5 were on done loregarden bugs. Twelve of the
rest are mid-flight records whose Prevention names a test the implement stage
has not written yet — normal state, not staleness — and the others resolve
against another checkout root, where judging them against this tree is a false
positive.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.fix_coverage import (
    JEST_TEST_REF,
    PY_TEST_REF,
    FixCoverage,
    latest_fix_coverage,
    needs_fix_coverage,
)
from loregarden.services.fix_coverage_check_script import CHECK_SCRIPT, load_check
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The registry every invariant is scheduled from, as the PR check names it.
REGISTRY_PATH = "server/loregarden/services/invariant_registry.py"


PREVENTION = "Prevention"
REENTRY = "Re-entry"


class RecordUnreadable(RuntimeError):
    """A done bug's recorded fix coverage could not be read.

    Never an empty answer. "No record names these paths" and "a record could not
    be read" are both the empty list if you let them be, and the second one must
    refuse a landing rather than pass it: a gate that examined nothing is
    indistinguishable from one that passed.
    """


@dataclass(frozen=True)
class PointerRecord:
    """One reference a done bug's record names, and who owes it."""

    ticket_id: str
    external_id: str
    #: ``Prevention`` or ``Re-entry``, spelled as the PR section's field label.
    field: str
    #: The reference as recorded: a `path::name` pointer, or a backticked
    #: invariant name. What a refusal quotes back to the operator.
    value: str

    @property
    def sort_key(self) -> tuple[str, str, str]:
        return (self.external_id, self.field, self.value)


def done_bugs(session: Session, workspace: Workspace) -> list[Ticket]:
    """The workspace's done bug tickets, oldest first by external id."""
    tickets = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == workspace.id,
            Ticket.state == TicketState.DONE,
            Ticket.work_item_type == WorkItemType.BUG,
        )
    ).all()
    return sorted(
        (ticket for ticket in tickets if needs_fix_coverage(ticket)),
        key=lambda ticket: ticket.external_id or ticket.id,
    )


def done_tickets_with_a_record(session: Session, workspace: Workspace) -> list[Ticket]:
    """The workspace's done tickets that carry a fix-coverage record, by external id.

    Wider than `done_bugs` on purpose, and the difference is a census row.
    `pr_fix_coverage_check` keys on the PR being a `fix:` PR, never on the
    owning ticket's `work_item_type`, so a record exists on tickets
    `needs_fix_coverage` would not ask one of — lg-work-model-2925 is done, is a
    FEATURE, and carries a record whose Prevention resolves nowhere. Asking
    "is it done, and does it carry a record" rather than "is it a bug" is what
    makes the `fix_coverage_pointers_resolve` invariant report it.

    The landing-side `records_naming` stays on `done_bugs`: what a candidate is
    refused for is the set `tree_fix_section` would have rendered anyway.
    """
    carries_a_record = select(Artifact.ticket_id).where(Artifact.kind == ArtifactKind.FIX_COVERAGE)
    tickets = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == workspace.id,
            Ticket.state == TicketState.DONE,
            col(Ticket.id).in_(carries_a_record),
        )
    ).all()
    return sorted(tickets, key=lambda ticket: ticket.external_id or ticket.id)


def _coverage_of(session: Session, ticket: Ticket) -> FixCoverage | None:
    try:
        return latest_fix_coverage(session, ticket)
    except ValueError as exc:
        raise RecordUnreadable(str(exc)) from exc


def _prevention_references(value: str) -> Iterator[tuple[str, str]]:
    """``(path, reference)`` for every Prevention pointer in ``value``."""
    for match in PY_TEST_REF.finditer(value):
        yield match["path"], f"{match['path']}::{match['name']}"
    for match in JEST_TEST_REF.finditer(value):
        yield match["path"], f'{match["path"]}::"{match["name"]}"'


def _reentry_source_paths(root: Path) -> set[str]:
    """Every file a Re-entry reference is broken by, asked of the check itself.

    `registered_invariants` reads the registry AND every module it imports an
    upper-case constant from, so a rename in one of those de-registers an
    invariant exactly as an edit to the registry does. This used to guess that
    set from the file name — `invariant` in the basename — which exempted the
    38 of 94 modules the live registry imports from whose name carries no such
    marker (`block_cause.py`, `stranded_resolver_pins.py`,
    `answered_question_blocks.py`, ...), and left every one of them a route a
    landing could break a done ticket's Re-entry reference through unrefused.

    Still no second answer: `invariant_source_paths` is the check's own, and the
    check remains the only thing that decides whether a reference resolves.
    """
    check = load_check(root)
    if check is None:
        logger.warning(
            "%s holds no %s, so only the registry itself is read as naming a Re-entry reference",
            root,
            CHECK_SCRIPT,
        )
        return {REGISTRY_PATH}
    try:
        return {REGISTRY_PATH, *check.invariant_source_paths(root)}
    except (OSError, SyntaxError) as exc:
        logger.warning(
            "%s's invariant registry could not be read, so only the registry itself is read "
            "as naming a Re-entry reference: %s",
            root,
            exc,
        )
        return {REGISTRY_PATH}


def records_of(session: Session, ticket: Ticket) -> list[PointerRecord]:
    """Every reference ``ticket``'s latest record names, or [] when it has none.

    Raises `RecordUnreadable` for a record this control plane wrote and can no
    longer read: that is a defect, not an answer.
    """
    coverage = _coverage_of(session, ticket)
    if coverage is None or coverage.not_a_state_bug:
        return []
    external_id = ticket.external_id or ticket.id[:8]
    found = [
        PointerRecord(
            ticket_id=ticket.id, external_id=external_id, field=PREVENTION, value=reference
        )
        for _path, reference in _prevention_references(coverage.prevention)
    ]
    found += [
        PointerRecord(
            ticket_id=ticket.id, external_id=external_id, field=REENTRY, value=f"`{name}`"
        )
        for name in coverage.invariants
    ]
    return found


def records_naming(
    session: Session, workspace: Workspace, paths: Collection[str], *, root: Path
) -> list[PointerRecord]:
    """The done bugs' references ``paths`` can break, ordered by owning external id.

    A Prevention reference is named by the file its pointer gives. A Re-entry
    reference is named by any file `registered_invariants` reads in ``root``:
    the registry a candidate de-registers an invariant from, or any module the
    registry imports it from, where a rename does the same thing.

    ``root`` is the checkout the records are judged against — the candidate's
    own tree at a landing, so the registry read is the one the candidate ships.
    """
    wanted = {str(path) for path in paths}
    registry = bool(wanted & _reentry_source_paths(root))
    found: list[PointerRecord] = []
    for ticket in done_bugs(session, workspace):
        coverage = _coverage_of(session, ticket)
        if coverage is None or coverage.not_a_state_bug:
            continue
        external_id = ticket.external_id or ticket.id[:8]
        for path, reference in _prevention_references(coverage.prevention):
            if path in wanted:
                found.append(
                    PointerRecord(
                        ticket_id=ticket.id,
                        external_id=external_id,
                        field=PREVENTION,
                        value=reference,
                    )
                )
        if registry:
            found += [
                PointerRecord(
                    ticket_id=ticket.id, external_id=external_id, field=REENTRY, value=f"`{name}`"
                )
                for name in coverage.invariants
            ]
    return sorted(found, key=lambda record: record.sort_key)


def tickets_of(session: Session, records: Collection[PointerRecord]) -> list[Ticket]:
    """The distinct tickets ``records`` belong to, in external-id order."""
    seen: dict[str, Ticket] = {}
    for record in records:
        if record.ticket_id in seen:
            continue
        ticket = session.get(Ticket, record.ticket_id)
        if ticket is not None:
            seen[record.ticket_id] = ticket
    return sorted(seen.values(), key=lambda ticket: ticket.external_id or ticket.id)
