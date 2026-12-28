"""A canary ticket never lands, never opens a pull request and never joins the merge queue.

The nightly canary (`nightly_canary`) runs a workspace's whole workflow on a
seeded ticket to find what would stop a real one. Everything up to the terminal
stage is the same pipeline real tickets take; what happens *after* it is not:
its work must not reach the integration branch, the remote, or the base.

So every writer on that path asks here first and refuses a canary, in its own
failure vocabulary (`LandResult`, `PublishOutcome`, `Admission`, a ValueError).
`CANARY_REFUSING_WRITERS` names them, and `test_nightly_canary` holds the list
to the source: each named writer calls `canary_refusal`, and every place that
runs `gh pr create` sits inside one. `landing.land_before_done` asks too, but
does not fail: reaching it *is* the canary's pass, so it finishes the ticket
without landing anything.

Small and dependency-light on purpose: the writers it guards import it.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket, WorkspaceCanaryRun
from sqlmodel import Session, col, or_, select

#: Every function on the land / publish / pull-request / merge-queue path that
#: refuses a canary, as ``module:function``. Held to the source by
#: `test_nightly_canary.test_every_named_writer_refuses_a_canary_in_its_source`.
CANARY_REFUSING_WRITERS: tuple[str, ...] = (
    "loregarden.services.landing:land_before_done",
    "loregarden.services.land_ticket:land_ticket",
    "loregarden.services.publish_tree:publish_tree",
    "loregarden.services.merge_queue:enqueue",
    "loregarden.services.github_pr_service:create_ticket_pull_request",
)


def canary_run_for(session: Session, ticket: Ticket) -> WorkspaceCanaryRun | None:
    """The canary row naming ``ticket`` or its parent, or None for real work.

    A canary is two levels deep (a milestone and one feature), so the ticket
    and its parent cover every ticket a canary owns, including a child an agent
    might file under the feature.
    """
    ids = [ticket.id]
    if ticket.parent_ticket_id:
        ids.append(ticket.parent_ticket_id)
    return session.exec(
        select(WorkspaceCanaryRun).where(
            or_(
                col(WorkspaceCanaryRun.canary_ticket_id).in_(ids),
                col(WorkspaceCanaryRun.canary_root_ticket_id).in_(ids),
            )
        )
    ).first()


def canary_refusal(session: Session, ticket: Ticket, *, writer: str) -> str | None:
    """Why ``writer`` must not act on ``ticket``, or None when it is not a canary."""
    run = canary_run_for(session, ticket)
    if run is None:
        return None
    return (
        f"{ticket.external_id or ticket.id} is the nightly canary for {run.night}; "
        f"{writer} refuses it: a canary never lands, publishes or opens a pull request."
    )
