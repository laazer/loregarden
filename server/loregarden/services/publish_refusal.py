"""A tree publish refused by a done ticket's stale fix-coverage record: stand, name, route.

Extracted from `publish_tree` (lg-carry-product-3506), which had none of this.
The landing path has all of it already — `landing_refused` keys a standing
refusal on (tips, inputs_digest), and `landing._offer_landing_repair` arms a
repair turn on exactly the stage a ticket is parked on — and the publish path
had a `return` instead. So on 2026-12-24 `integration/lg-carry-product-817` cut
seven candidates in fourteen hours, every one refused by
`pr_fix_coverage_check` on lg-carry-product-3279's Prevention pointer, and filed
ten cards (nine ignored) that named only the branch and the cut sha.

Three jobs, none of them new:

* **stand.** A refusal is remembered against (base_sha, tip, inputs_digest) and
  consulted before the next pass cuts anything. The digest is taken over the
  ASSEMBLED `tree_fix_section` body, never the root's own record: a milestone
  root has no record, so a digest over it would never move and correcting a
  child's record would leave the tree frozen (lg-carry-product-831's shape).
* **name.** The check's own finding is parsed ONCE, beside the command that
  produced it (`fix_coverage_proof.stale_records`), and the card, the
  blocking-issue line and the repair brief are all composed from the
  `StaleRecord`s it returns. A second parser for one fact is the hole this
  ticket's inherited learning names.
* **route.** Every named record arms a repair turn on ITS OWN ticket's parked
  stage — not the root's, which owns no record here — bounded by
  `max_conflict_resolve_attempts`. A done ticket's workflow is closed, and
  `db.closed_workflow_guard` closes a pin armed on it again at the next flush,
  so the owner is reopened first: a ticket that owes a correction is not done.
  That also takes it out of `SETTLED_TICKET_STATES`, which
  `stranded_resolver_pins.stranded_resolver_tickets` excludes, so the periodic
  sweep can serve the pin as well as the start this arm makes.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from loregarden.agents.registry import REPAIR_AGENT_ID, get_agent
from loregarden.core.timestamps import as_utc
from loregarden.models.domain import Artifact, ArtifactKind, Ticket, TicketState, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.block_repair import repair_pinned, repair_turns_spent
from loregarden.services.fix_coverage_pointers import RecordUnreadable, records_of
from loregarden.services.fix_coverage_proof import (
    FixCoverageRefusal,
    StaleRecord,
    blocking_issue_line,
    stale_records,
)
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.land_verification import VerifyOutcome
from loregarden.services.land_verify_inputs import inputs_digest, verification_inputs
from loregarden.services.repair_brief import arm_repair_turn
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tree_fix_section import tree_fix_section
from loregarden.services.workflow_service import (
    resolve_ticket_stages,
    resolve_ticket_transitions,
    workflow_instance_for,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The artifact the output of a refused cut is filed under, named here because
#: the card points a person at it by this title.
OUTPUT_TITLE = "Publish verification output"
#: Re-exported: the value objects and the 200-character line live beside the
#: proof whose output they read (`fix_coverage_proof`), because
#: `land_verification` composes a landing's refusal from them too and cannot
#: import this module — it is imported BY it.
__all__ = [
    "FixCoverageRefusal",
    "StaleRecord",
    "blocking_issue_line",
    "refusal_from",
]
#: Where the standing refusal for one branch lives. One row per branch, rewritten.
REFUSAL_TITLE = "Publish refused"

#: How many stale records the card names before it counts the rest (D3). A card
#: listing all of them is past the brief's height clamp and reads as a wall.
NAMED_ON_THE_CARD = 3

#: A pytest summary line naming a test that failed or errored.
_FAILURE_LINE = re.compile(r"^(FAILED|ERROR) \S")
#: How many of them the card carries; the artifact has the rest.
_CARD_FAILURE_LINES = 10


def refusal_from(outcome: VerifyOutcome) -> FixCoverageRefusal | None:
    """The fix-coverage refusal ``outcome`` carries, or None if it is not one.

    Keyed on `VerifyOutcome.deterministic`, the flag `_verify_in` set beside the
    command it built as the proof — never on matching the command's text.
    """
    if outcome.ok or not outcome.deterministic:
        return None
    return stale_records(outcome.output)


# ---- the standing refusal -------------------------------------------------


@dataclass(frozen=True)
class StandingRefusal:
    """A refusal remembered against the inputs that decided it."""

    branch: str
    base_sha: str
    tip: str
    inputs: str
    refusal: FixCoverageRefusal
    first_at: datetime
    count: int


def coverage_inputs(session: Session, root: Ticket, workspace: Workspace, *, branch: str) -> str:
    """The digest of everything a publish's verdict depends on besides its tips.

    The fix-coverage part is the ASSEMBLED tree body, so correcting ANY child's
    record moves it and the tree earns another cut.
    """
    automation = resolve_git_automation(workspace, root)
    if not automation.land_verify_commands:
        return ""
    return inputs_digest(
        verification_inputs(
            workspace,
            resolve_workspace_root(workspace),
            commands=automation.land_verify_commands,
            footprint=str(automation.land_verify_capacity_footprint),
            coverage_body=tree_fix_section(session, root, branch=branch),
        )
    )


def _row(session: Session, root: Ticket, branch: str) -> Artifact | None:
    return session.exec(
        select(Artifact)
        .where(
            Artifact.ticket_id == root.id,
            Artifact.kind == ArtifactKind.LOG,
            Artifact.title == f"{REFUSAL_TITLE} — {branch}",
        )
        .order_by(col(Artifact.created_at).desc())
    ).first()


def _read(row: Artifact | None) -> StandingRefusal | None:
    if row is None:
        return None
    try:
        stored = json.loads(row.content_json or "{}")
        records = tuple(StaleRecord(**record) for record in stored.get("records", []))
        return StandingRefusal(
            branch=stored["branch"],
            base_sha=stored.get("base_sha", ""),
            tip=stored.get("tip", ""),
            inputs=stored.get("inputs", ""),
            refusal=FixCoverageRefusal(
                records=records, unattributable=stored.get("unattributable", "")
            ),
            first_at=as_utc(datetime.fromisoformat(stored["first_at"])),
            count=int(stored.get("count", 0)),
        )
    except (KeyError, TypeError, ValueError):
        logger.warning(
            "publish refusal %s cannot be read; the next pass cuts again rather than "
            "standing on a record nobody can inspect",
            row.id,
        )
        return None


def _write(session: Session, root: Ticket, standing: StandingRefusal) -> None:
    row = _row(session, root, standing.branch) or Artifact(
        ticket_id=root.id,
        kind=ArtifactKind.LOG,
        title=f"{REFUSAL_TITLE} — {standing.branch}",
    )
    row.content_json = json.dumps(
        {
            "branch": standing.branch,
            "base_sha": standing.base_sha,
            "tip": standing.tip,
            "inputs": standing.inputs,
            "records": [vars(record) for record in standing.refusal.named],
            "unattributable": standing.refusal.unattributable,
            "first_at": standing.first_at.isoformat(),
            "count": standing.count,
        }
    )
    session.add(row)
    session.commit()


def standing_refusal(
    session: Session, root: Ticket, *, branch: str, base_sha: str, tip: str, inputs: str
) -> StandingRefusal | None:
    """The refusal that still answers for exactly these inputs, or None.

    A failing fix-coverage check does not change its mind, so the refusal stands
    until one of the three moves. ``inputs`` of "" never stands: nothing says
    what the publish was verified against.
    """
    standing = _read(_row(session, root, branch))
    if standing is None or not inputs:
        return None
    if (standing.base_sha, standing.tip, standing.inputs) != (base_sha, tip, inputs):
        return None
    return standing


def remember_refusal(
    session: Session,
    root: Ticket,
    *,
    branch: str,
    base_sha: str,
    tip: str,
    inputs: str,
    refusal: FixCoverageRefusal,
) -> None:
    """Record what refused this cut, keeping the count of an unchanged refusal."""
    held = _read(_row(session, root, branch))
    same = held is not None and held.refusal.fingerprint == refusal.fingerprint
    _write(
        session,
        root,
        StandingRefusal(
            branch=branch,
            base_sha=base_sha,
            tip=tip,
            inputs=inputs,
            refusal=refusal,
            first_at=held.first_at if same and held else utcnow(),
            count=held.count if same and held else 0,
        ),
    )


def count_refusal(
    session: Session, root: Ticket, *, branch: str, refusal: FixCoverageRefusal
) -> tuple[int, datetime]:
    """Count this refusal and return (how many times, since when).

    The one writer of the count, so a card filed and a card refreshed are counted
    the same way. A refusal whose fingerprint differs from the one held starts
    again at one: it is a different refusal, not a repeat.
    """
    held = _read(_row(session, root, branch))
    same = held is not None and held.refusal.fingerprint == refusal.fingerprint
    first_at = held.first_at if same and held else utcnow()
    count = (held.count if same and held else 0) + 1
    _write(
        session,
        root,
        StandingRefusal(
            branch=branch,
            base_sha=held.base_sha if same and held else "",
            tip=held.tip if same and held else "",
            inputs=held.inputs if same and held else "",
            refusal=refusal,
            first_at=first_at,
            count=count,
        ),
    )
    return count, first_at


def clear_refusal(session: Session, root: Ticket, *, branch: str) -> None:
    """Forget the standing refusal for ``branch``; the publish succeeded."""
    row = _row(session, root, branch)
    if row is not None:
        session.delete(row)
        session.commit()


# ---- what a person reads --------------------------------------------------


def _record_sentence(record: StaleRecord, branch: str, *, first: bool) -> str:
    if first:
        return (
            f"{record.external_id}'s fix coverage is stale: **{record.field}** names "
            f"`{record.value}`, which no longer resolves in the checkout. Until that record "
            f"is corrected, `{branch}` cannot publish."
        )
    return (
        f"{record.external_id}'s fix coverage is stale too: **{record.field}** names "
        f"`{record.value}`."
    )


def refusal_impact(
    refusal: FixCoverageRefusal,
    *,
    branch: str,
    detail: str,
    count: int,
    first_at: datetime,
) -> str:
    """The card's body: whose record is wrong, before the branch and the cut.

    Ordered that way on purpose (D1). Nine of the ten cards filed on 2026-12-24
    were ignored, and every one of them opened with the branch and the cut sha —
    two facts the operator already had — and named neither the ticket that owed
    the fix nor the field nor the value.
    """
    parts: list[str] = []
    if refusal.named:
        named = refusal.named[:NAMED_ON_THE_CARD]
        parts += [
            _record_sentence(record, branch, first=index == 0) for index, record in enumerate(named)
        ]
        rest = len(refusal.named) - len(named)
        if rest:
            plural = "s" if rest > 1 else ""
            parts.append(
                f"…and {rest} more stale fix-coverage record{plural} in this tree — the full "
                f"list is in the '{OUTPUT_TITLE}' artifact on the Outputs tab."
            )
    else:
        parts.append(
            "The fix coverage check refused this publish, and its finding could not be "
            "attributed to a ticket, a field and a value, so no ticket can be named here. "
            f"The check said: {refusal.unattributable} The whole output is in the "
            f"'{OUTPUT_TITLE}' artifact on the Outputs tab."
        )
    if count > 1:
        parts.append(
            f"Refused {count} times since {first_at.strftime('%Y-%m-%d %H:%M')} UTC; "
            "no new cut was taken."
        )
    parts.append(detail)
    if refusal.named:
        parts.append(
            "Publishing again will be refused on the same record until it is corrected — fix "
            f"{refusal.named[0].external_id}'s {refusal.named[0].field} pointer first."
        )
    parts.append(
        "This card closes when a publish succeeds, or once the base holds the branch's work."
    )
    return "\n\n".join(parts)


def failure_lines(output: str) -> list[str]:
    """The suite's FAILED/ERROR summary lines, which the card's excerpt never has.

    `verdict.detail` is sized for a 200-character blocking issue and keeps the
    output's tail only while it fits, so a suite whose last line is long (the
    wall-time summary always is) leaves the card with the command and nothing
    it said. The card has no such limit, and these lines are what a person acts on.
    """
    stripped = (line.strip() for line in output.splitlines())
    return [line for line in stripped if _FAILURE_LINE.match(line)][:_CARD_FAILURE_LINES]


def file_verify_output(
    session: Session, root: Ticket, verdict: VerifyOutcome, *, branch: str, head: str
) -> str:
    """File the refused cut's full output on the root, and return its title.

    A `log`, not a `land_verification` receipt: receipts are read as the ticket's
    LANDING verdicts (`landing_status`, coverage), and a publish refusal is not a
    refused landing.
    """
    title = f"{OUTPUT_TITLE} — {branch} @ {head[:12]}"
    session.add(
        Artifact(
            ticket_id=root.id,
            kind=ArtifactKind.LOG,
            title=title,
            content_json=json.dumps(
                {
                    "branch": branch,
                    "candidate_sha": head,
                    "outcome": verdict.outcome.value,
                    "command": verdict.command,
                    "exit_code": verdict.exit_code,
                    "output": verdict.output,
                }
            ),
        )
    )
    session.commit()
    return title


def refusal_detail(
    session: Session, root: Ticket, verdict: VerifyOutcome, *, branch: str, head: str
) -> str:
    """Why the cut must not be pushed, with its output filed."""
    title = file_verify_output(session, root, verdict, branch=branch, head=head)
    failures = "".join(f"\n{line}" for line in failure_lines(verdict.output))
    return (
        f"{branch} was not published: its cut {head[:12]} fails verification. {verdict.detail}"
        f'{failures}\nFull output: the ticket\'s "{title}" artifact.'
    )


def standing_detail(standing: StandingRefusal) -> str:
    """Why nothing was cut this pass."""
    return (
        f"{standing.branch} was not published: its cut {standing.tip[:12]} fails verification, "
        "and nothing the verdict depends on has moved since, so no new cut was taken. "
        f'Full output: the ticket\'s "{OUTPUT_TITLE}" artifact.'
    )


# ---- routing it to the ticket that owes the fix ---------------------------


def _brief(records: Sequence[StaleRecord], branch: str) -> str:
    """What the owner is told. EVERY one of its stale references, not the first.

    A ticket can own more than one — lg-carry-product-2759 in the census carries
    a stale Re-entry AND a stale Prevention — and a brief naming one of two
    sends the agent back for a second turn on the half it was never shown, at
    the cost of one of the bounded `max_conflict_resolve_attempts`.
    """
    named = ", ".join(f"{record.field} `{record.value}`" for record in records)
    resolves = "resolve" if len(records) > 1 else "resolves"
    return (
        f"Your fix coverage names {named}, which no longer {resolves} in "
        f"this checkout, so `{branch}` cannot publish and every ticket in that tree is held "
        "behind it. Nothing renamed it on your behalf and nothing will: find what now proves "
        "this fix and re-record all four answers with `loregarden_record_fix_coverage`. If the "
        "test is gone and nothing replaced it, write the test. Do not point the record at a "
        "test that does not prove the fix."
    )


def _its_own(
    session: Session, owner: Ticket, records: Sequence[StaleRecord]
) -> tuple[StaleRecord, ...]:
    """The records ``owner``'s own latest fix coverage actually names.

    The external id was read out of a rendered `#### <id>: <title>` heading, and
    being named here is not cosmetic: the owner is REOPENED and a repair agent
    is dispatched at it. `tree_fix_section._block` now writes the title on one
    line so no heading can be forged, and this is the second lock — a ticket
    whose own record does not carry the value is left to the card rather than
    reopened on somebody else's finding.
    """
    try:
        mine = {record.value for record in records_of(session, owner)}
    except RecordUnreadable as exc:
        logger.warning(
            "%s was named by the fix-coverage refusal and its own record cannot be read, so "
            "nothing is armed on it: %s",
            owner.external_id,
            exc,
        )
        return ()
    kept = tuple(record for record in records if _parts(record.value) <= mine)
    for record in records:
        if record not in kept:
            logger.warning(
                "the refusal names %s %s `%s`, which that ticket's own fix-coverage record "
                "does not carry; it is left on the card rather than reopened",
                owner.external_id,
                record.field,
                record.value,
            )
    return kept


def _parts(value: str) -> set[str]:
    """The references inside one finding's value; the check joins several with ", "."""
    return {part.strip() for part in value.split(",") if part.strip()}


def arm_record_turns(
    session: Session,
    root: Ticket,
    workspace: Workspace,
    refusal: FixCoverageRefusal,
    *,
    branch: str,
) -> list[str]:
    """Arm a repair turn on each named record's OWN ticket. Returns who was armed.

    One per record, on the stage that ticket is parked on — which for a done bug
    is its terminal stage, exactly where `_offer_landing_repair` arms — and never
    on the root, which owns no record here.
    """
    automation = resolve_git_automation(workspace, root)
    if not automation.auto_resolve_conflicts or get_agent(REPAIR_AGENT_ID) is None:
        return []
    armed: list[str] = []
    for external_id, records in _by_owner(refusal).items():
        owner = session.exec(
            select(Ticket).where(
                Ticket.workspace_id == workspace.id, Ticket.external_id == external_id
            )
        ).first()
        if owner is None or owner.id == root.id:
            continue
        mine = _its_own(session, owner, records)
        if not mine:
            continue
        if _arm(session, owner, automation.max_conflict_resolve_attempts, mine, branch=branch):
            armed.append(external_id)
    return armed


def _by_owner(refusal: FixCoverageRefusal) -> dict[str, list[StaleRecord]]:
    """ALL of each ticket's named records, keyed by owner, in `named` order.

    One turn per ticket, told about every field of its record that is stale —
    not one turn built from whichever record `next(...)` reached first.
    """
    grouped: dict[str, list[StaleRecord]] = {}
    for record in refusal.named:
        grouped.setdefault(record.external_id, []).append(record)
    return grouped


def _arm(
    session: Session, owner: Ticket, attempts: int, records: Sequence[StaleRecord], *, branch: str
) -> bool:
    stage_key = owner.workflow_stage_key
    if repair_pinned(owner, stage_key):
        # Already armed and waiting for the loop that will consume it. Re-arming
        # spends nothing, but re-serving does: `serve_stranded_resolver` reads the
        # previous orchestration, finds it started nothing yet, and BLOCKS the
        # stage — clearing the very pin this refusal armed. Every pass of a
        # standing refusal would then undo the routing of the one before it.
        return True
    if not _reopened(session, owner):
        return False
    instance = workflow_instance_for(session, owner.id)
    _, stages = resolve_ticket_stages(session, owner)
    if instance is None or not stages or not stage_key:
        logger.warning(
            "%s owes a stale fix-coverage record and has no workflow instance to arm; the "
            "publish card is the only thing naming it",
            owner.external_id,
        )
        return False
    if repair_turns_spent(session, owner, stage_key) >= attempts:
        # The bound `_offer_landing_repair` is under. A refusal that cannot be
        # fixed must not re-arm the same stage forever, which is the loop this
        # ticket is about wearing the fix's hat.
        logger.warning(
            "%s has spent its %d repair turn(s) on '%s'; its stale fix-coverage record is "
            "left to a person on the publish card",
            owner.external_id,
            attempts,
            stage_key,
        )
        return False
    arm_repair_turn(
        session,
        owner,
        instance,
        stages,
        resolve_ticket_transitions(session, owner),
        stage_key=stage_key,
        brief=_brief(records, branch),
    )
    session.add(owner)
    session.add(instance)
    session.commit()
    _make_consumable(session, owner)
    return True


#: Who the reopen is recorded as, so `reopen_if_sweep_closed`'s rule — a ticket a
#: person closed is theirs — can tell this apart from an operator's close.
REFUSAL_ACTOR = "publish-refusal"


def _reopened(session: Session, owner: Ticket) -> bool:
    """Reopen a closed owner so its armed turn is a turn. False when it must not be.

    A done ticket's workflow is closed, and `db.closed_workflow_guard` closes it
    again at the next flush: a pin armed on a `wont_do` stage is not a turn, it
    is a field nobody reads. So a ticket that owes a correction is not done, and
    is moved back to `backlog` (`DONE -> BACKLOG` is the state machine's one
    reopen) before the pin is set, which also takes it out of
    `SETTLED_TICKET_STATES` so the periodic sweep can serve the pin too.

    A ticket whose state a person locked is theirs: nothing is armed, and the
    publish card still names the record.
    """
    if owner.state not in CLOSED_TICKET_STATES:
        return True
    if owner.state_locked:
        logger.warning(
            "%s owes a stale fix-coverage record and its state is locked; it is left on the "
            "publish card rather than reopened",
            owner.external_id,
        )
        return False
    try:
        choose(session, owner, TicketState.BACKLOG, actor=REFUSAL_ACTOR, emit=False)
    except Exception:  # noqa: BLE001 — reported, and the card still names the record
        logger.exception(
            "%s could not be reopened for its stale fix-coverage record; no repair turn is "
            "armed and the publish card carries it",
            owner.external_id,
        )
        session.rollback()
        return False
    session.add(owner)
    session.commit()
    logger.warning(
        "%s was reopened: its recorded fix coverage no longer resolves, which is work it owes",
        owner.external_id,
    )
    return True


def _make_consumable(session: Session, owner: Ticket) -> None:
    """Start or queue an orchestration for the pin just armed.

    A pin is consumed only by an orchestration's loop, and
    `stranded_resolver_pins.stranded_resolver_tickets` excludes
    `SETTLED_TICKET_STATES` — a done ticket is settled — so the periodic sweep
    will NEVER serve one armed here. Without this the turn is a dead guard and
    the card alone carries the routing.

    Imported here rather than at module scope: `stranded_resolver_pins` reaches
    `services.landing`, which imports `tree_publish_scheduler`, which imports
    this module.
    """
    from loregarden.services.stranded_resolver_pins import serve_stranded_resolver

    try:
        serve_stranded_resolver(session, owner)
    except Exception:  # noqa: BLE001 — the turn is armed either way; see below
        # The pin stands and the card names the record, so the routing is not
        # lost; an orchestration that could not be started is logged rather than
        # taking the whole publish down with it.
        logger.exception(
            "could not start an orchestration for %s's armed fix-coverage repair turn",
            owner.external_id,
        )
