"""Delivery recorded for a ticket a plain PR put on the base, outside the pipeline.

`base_delivery.record_base_holdings` only asks about tickets that landed through
the control plane: `_awaiting` requires `landed_sha`, which `land_ticket` writes.
A ticket whose work reached the base another way — an interactive session's
branch, merged on GitHub by a person — never gets asked, so `on_base_sha` stays
empty and the initiative done ledger reads it as "done, no landing recorded"
forever. Measured read-only on the live database 2026-12-12 (lg-carry-product-3276):
467 done loregarden tickets have no `landed_sha`, and 113 of them are named by a
commit on origin/main.

**What counts as proof.** Every PR body in these repositories carries
``Ticket: <external id>`` on a line of its own, and the squash merge keeps the
body, so the base's history says which ticket each commit delivered. That line
in a commit the base holds is the delivery record the pipeline would have
written. Over the same read: 113 tickets named that way are done and one
(lg-reference-sources-1613) is still open, which is why only a *done* ticket's
trailer is read as delivery — an open ticket's names a commit on the way to it.

Only `on_base_sha` is written, through `landing_state.deliver` (the ticket is
``delivered_only``): these reached the base through GitHub's checks, not a
landing loregarden ran.

Read-only against git: one `git log` per workspace per pass (56 ms over main's
1467 commits, measured 2026-12-12), and only when the workspace has a done
ticket with no landing to ask about.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Ticket, TicketState, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.landing_state import deliver
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: ``Ticket: <external id>`` on a line of its own, anywhere in a commit message.
#: Not git's own trailer parser: the line sits at the top of the body as often as
#: the bottom, and `%(trailers)` only reads the last paragraph.
#:
#: Public, because it is the shape this reader will settle and nothing else: the
#: queue's squash message is composed to conform to it (`merge_queue_squash_names`)
#: and an invariant asks whether a landed commit satisfies it. A second spelling
#: of it elsewhere is the defect those two exist to close.
#:
#: **It returns the id and only the id.** The capture group *is* the external-id
#: shape, so nothing this reader hands back can resolve to no ticket — the
#: charset before it (``[A-Za-z0-9][A-Za-z0-9._-]*``) read
#: ``Ticket: lg-milestone-that-2463.`` as a name with the period still on it,
#: and ``Ticket: none`` as a ticket called ``none``, both of which the queue
#: would then have written onto a squash (lg-carry-product-3303, C8).
#:
#: What may follow the id, because main's history carries it: a closing
#: backtick, a trailing period, and a parenthetical. What may not: anything
#: else, so ``Ticket: lg-foo-12-bar`` reads as nothing rather than as the
#: truncated ``lg-foo-12``. The id has to sit immediately after ``Ticket:`` —
#: ``Ticket: none. … lg-milestone-that-2622 …`` is a real line on main that
#: declares no ticket and names someone else's, and a reader searching the
#: whole line would settle that one against a commit that did not deliver it.
#: `[ \t]`, never `\s`, so MULTILINE cannot let a match cross a line.
TICKET_TRAILER = re.compile(
    r"^Ticket:[ \t]*`?([a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d+)`?\.?(?:[ \t]+\([^\n]*)?[ \t]*$",
    re.MULTILINE,
)

#: NUL between sha and body, \x01 between commits: a commit message holds
#: newlines and blank lines, so no line-oriented separator is safe.
_FORMAT = "%H%x00%B%x01"


@dataclass(frozen=True)
class TrailerDelivery:
    """A done ticket with no landing, and the commit on the base that names it."""

    ticket: Ticket
    commit: str
    base: str


def _done_without_a_landing(session: Session, workspace: Workspace) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket).where(
                col(Ticket.workspace_id) == workspace.id,
                col(Ticket.state) == TicketState.DONE,
                col(Ticket.landed_sha) == "",
                col(Ticket.on_base_sha) == "",
            )
        ).all()
    )


def _named_on_the_base(repo_root: Path, base: str) -> dict[str, str]:
    """External id → the newest commit on ``base`` whose message names it.

    The newest, because a ticket delivered over several commits is held by the
    last of them. Returns empty when git cannot answer, which is reported by the
    caller as nothing found rather than as a delivery.
    """
    done = None
    for ref in (f"origin/{base}", base):
        done = run_git(
            ["log", ref, f"--format={_FORMAT}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode == 0:
            break
    if done is None or done.returncode != 0:
        detail = done.stderr.strip() if done is not None else "no base ref to read"
        logger.warning("Cannot read %s's history in %s: %s", base, repo_root, detail)
        return {}
    newest: dict[str, str] = {}
    for record in done.stdout.split("\x01"):
        sha, sep, body = record.partition("\x00")
        if not sep:
            continue
        sha = sha.strip()
        for match in TICKET_TRAILER.finditer(body):
            newest.setdefault(match.group(1), sha)
    return newest


def deliveries_on_the_base(session: Session, workspace: Workspace) -> list[TrailerDelivery]:
    """Done tickets in ``workspace`` with no landing that a commit on its base names."""
    awaiting = _done_without_a_landing(session, workspace)
    if not awaiting:
        return []
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return []
    base = base_branch(workspace)
    named = _named_on_the_base(repo_root, base)
    if not named:
        return []
    return [
        TrailerDelivery(ticket=ticket, commit=named[ticket.external_id], base=base)
        for ticket in awaiting
        if ticket.external_id and ticket.external_id in named
    ]


def all_deliveries_on_the_base(session: Session) -> list[TrailerDelivery]:
    """`deliveries_on_the_base` over every active workspace.

    A workspace whose git cannot be read is logged and the rest still run: one
    unreadable repository must not hide another's deliveries.
    """
    found: list[TrailerDelivery] = []
    for workspace in active_workspaces(session):
        try:
            found.extend(deliveries_on_the_base(session, workspace))
        except Exception:  # logged with traceback; one bad repo must not hide the others
            logger.exception("Reading deliveries off the base failed for %s", workspace.slug)
    return found


def record_deliveries(session: Session, deliveries: Sequence[TrailerDelivery]) -> int:
    """Write each delivery onto its ticket. Returns how many it wrote."""
    written = 0
    for delivery in deliveries:
        ticket = delivery.ticket
        if ticket.landed_sha or ticket.on_base_sha:
            continue
        written += deliver(session, ticket, delivery.commit, commit=False)
    if written:
        session.commit()
        logger.info("Recorded %d delivery(ies) a PR put on the base outside the pipeline", written)
    return written
