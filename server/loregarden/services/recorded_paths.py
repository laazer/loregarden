"""The paths a ticket's runs have recorded as theirs.

Its own module, below anything that touches git, because both the handoff
check (`handoff_committed_work`) and the execution-root resolver
(`ticket_worktree`) need it, and the resolver sits underneath the git services
the handoff check imports.
"""

from __future__ import annotations

import json

from loregarden.models.domain import AgentRun, Ticket
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from sqlmodel import Session, col, select


def ticket_recorded_paths(session: Session, ticket: Ticket) -> set[str]:
    """Every path this ticket's runs have claimed to touch.

    The same source `gate_recovery._ticket_changed_paths` reads. Usually
    empty, which is why it is never the only basis.
    """
    return {path for path in all_recorded_paths(session, ticket) if path}


def all_recorded_paths(session: Session, ticket: Ticket) -> set[str]:
    """The union of every run's recorded paths, as written, empty entries included."""
    rows = session.exec(
        select(AgentRun.changed_paths_json).where(AgentRun.ticket_id == ticket.id)
    ).all()
    paths: set[str] = set()
    for raw in rows:
        paths.update(json.loads(raw or "[]"))
    return paths


def paths_changed_since(
    session: Session, ticket: Ticket, since: AgentRun, *, settled_only: bool = False
) -> set[str] | None:
    """Everything later runs on this ticket changed, or None if that is unknown.

    A single later run with no changed-path record makes the whole diff unknown:
    the files it touched could be exactly the ones a review lens or a recheck
    depended on, and treating "we did not record it" as "it changed nothing" is
    how a lens gets skipped for a change it needed to see.

    ``settled_only`` leaves out runs still going. A run writing its own prompt asks
    with it: it and its sibling lanes have recorded nothing yet, and would make
    every answer unknown.
    """
    later = session.exec(
        select(AgentRun).where(
            col(AgentRun.ticket_id) == ticket.id,
            col(AgentRun.created_at) > since.created_at,
        )
    ).all()
    changed: set[str] = set()
    for run in later:
        if settled_only and run.status in UNFINISHED_RUN_STATUSES:
            continue
        if run.changed_paths_recorded_at is None:
            return None
        changed.update(json.loads(run.changed_paths_json or "[]"))
    return changed


def tickets_that_recorded_writing_nothing(session: Session, ticket_ids: list[str]) -> set[str]:
    """The ids of these tickets whose every run looked and wrote nothing.

    At least one run, and every run's `changed_paths_recorded_at` set with an
    empty record. A run with no record (`changed_paths_recorded_at` NULL) cannot
    say it wrote nothing, so one such run leaves its ticket out, as does a
    ticket with no runs at all.
    """
    if not ticket_ids:
        return set()
    rows = session.exec(
        select(
            AgentRun.ticket_id, AgentRun.changed_paths_json, AgentRun.changed_paths_recorded_at
        ).where(col(AgentRun.ticket_id).in_(ticket_ids))
    ).all()
    looked: set[str] = set()
    wrote_or_unknown: set[str] = set()
    for ticket_id, raw, recorded_at in rows:
        if recorded_at is None or any(json.loads(raw or "[]")):
            wrote_or_unknown.add(ticket_id)
        else:
            looked.add(ticket_id)
    return looked - wrote_or_unknown
