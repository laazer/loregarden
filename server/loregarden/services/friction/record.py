"""Filing a friction record: identity, insert-or-get, and what a later filing may change.

Identity is the LOOP — not the ticket and not the run. `claim_slug` is IMPORTED
from `services.asserted_not_proven.record` and never copied: it is a readable
60-character prefix plus a 12-character SHA-256 digest of the WHOLE statement,
and a folding or truncating key merges unrelated loops while the first write
always looks right. A copy here would fork the day that one changes.

`friction_loops.loop_key` carries a unique index and this module does
insert-or-get. Not insert-or-raise: a recurrence is the NORMAL path, and letting
the index raise would turn the second filing of every loop — the filing that
proves it recurs — into a failed tool call. SQLite has one writer, so the index
plus insert-or-get is the whole concurrency fix; there is no lock here.

What a later filing may do, and may not:

* appends one evidence row, always;
* advances `last_seen_at`, always;
* FILLS a blank `outside_judge` or `improvement_metric` and recomputes
  `actionable` — without which a loop whose first filing was incomplete stays
  incomplete forever and the signal is unrepairable;
* never changes a value the loop already has. A differing role, exit, owner
  workspace or answer is stored as a DISAGREEMENT on that filing's own evidence
  row. Dropping it loses what the second run thought; writing it onto the loop
  makes the row last-writer-wins, which is the quiet way a count starts lying.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import Ticket, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.services.asserted_not_proven.record import claim_slug
from loregarden.services.friction.schemas import FrictionRecord, normalize_loop
from sqlmodel import Session, select


def loop_key_for(loop: str) -> str:
    """The identity of ``loop``.

    `claim_slug` of the whitespace-normalized name. Two filings merge iff their
    normalized names are identical — case and punctuation significant.
    """
    return claim_slug(normalize_loop(loop))


def _resolve_workspace(session: Session, slug: str) -> Workspace:
    """R7. The roll-up's group headings ARE these slugs, and a heading naming a
    workspace that does not exist is a group nobody owns."""
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        raise ValueError(
            f"proposed_owner_workspace {slug!r} names no workspace; "
            "the roll-up groups loops by this slug"
        )
    return workspace


def _disagreement(loop: FrictionLoop, record: FrictionRecord, kept: tuple[str, ...]) -> str:
    """What this filing said that the loop does not say, naming field AND value.

    The value matters as much as the field: a reader of the evidence disclosure
    is trying to see what the second run thought, and "role differs" tells them
    nothing. ``kept`` names the answers that stayed as the loop had them, which
    a filled blank is not — filling a blank is a repair, not a disagreement.
    """
    differing = [
        f"{name}: {filed}"
        for name, filed, stored in (
            ("role", record.role.value, loop.role.value),
            ("proposed_exit", record.proposed_exit.value, loop.proposed_exit.value),
            (
                "proposed_owner_workspace",
                record.proposed_owner_workspace,
                loop.proposed_owner_workspace,
            ),
        )
        if filed != stored
    ]
    differing += [
        f"{name}: {filed}"
        for name, filed, stored in (
            ("outside_judge", record.outside_judge, loop.outside_judge),
            ("improvement_metric", record.improvement_metric, loop.improvement_metric),
        )
        if name in kept and filed != stored
    ]
    return "; ".join(differing)


def _fill_blank_answers(loop: FrictionLoop, record: FrictionRecord) -> tuple[str, ...]:
    """Fill the loop's unanswered judge/metric from this filing; return the rest.

    "Blank" is UNANSWERED, not empty: a loop whose first filing said "tbd" named
    no metric either, and leaving that unrepairable would be the same loss AC5's
    amendment exists to prevent. A value the loop already NAMES is never
    changed — the returned names are the ones a differing filing must disagree
    with instead.
    """
    unanswered = set(answers_missing_for(loop))
    kept: list[str] = []
    if "outside_judge" in unanswered and record.outside_judge:
        loop.outside_judge = record.outside_judge
    else:
        kept.append("outside_judge")
    if "improvement_metric" in unanswered and record.improvement_metric:
        loop.improvement_metric = record.improvement_metric
    else:
        kept.append("improvement_metric")
    return tuple(kept)


def _record_of(loop: FrictionLoop) -> FrictionRecord:
    """The loop's stored answers, read back through the model that judges them.

    So "is this loop actionable" has exactly one implementation
    (`FrictionRecord.answers_missing`) rather than one for the write and another
    for the read, which is how the roll-up's `incomplete` list comes to disagree
    with the `actionable` column beside it.
    """
    return FrictionRecord.model_construct(
        loop=loop.loop,
        role=loop.role,
        what_was_manual="",
        should_the_system_have_handled_it=False,
        proposed_exit=loop.proposed_exit,
        why_not_earlier=loop.why_not_earlier,
        outside_judge=loop.outside_judge,
        improvement_metric=loop.improvement_metric,
        proposed_owner_workspace=loop.proposed_owner_workspace,
    )


def answers_missing_for(loop: FrictionLoop) -> list[str]:
    """Which of the two answers this stored loop does not name. One rule, two readers."""
    return _record_of(loop).answers_missing()


def record_friction(
    session: Session, record: FrictionRecord, *, ticket: Ticket, run_id: str = ""
) -> dict[str, Any]:
    """File ``record`` against ``ticket``. One evidence row, and a loop row if new.

    Creates NO ticket and writes no artifact row. Returns the loop's key and its
    actionability AFTER this filing, so a filing that fills a blank answer
    reports the repair it made rather than the gap it arrived with.
    """
    _resolve_workspace(session, record.proposed_owner_workspace)
    now = utcnow()
    key = loop_key_for(record.loop)

    loop = session.exec(select(FrictionLoop).where(FrictionLoop.loop_key == key)).first()
    if loop is None:
        loop = FrictionLoop(
            loop_key=key,
            loop=record.loop,
            role=record.role,
            proposed_exit=record.proposed_exit,
            why_not_earlier=record.why_not_earlier,
            outside_judge=record.outside_judge,
            improvement_metric=record.improvement_metric,
            proposed_owner_workspace=record.proposed_owner_workspace,
            first_seen_at=now,
            last_seen_at=now,
        )
        disagreement = ""
    else:
        kept = _fill_blank_answers(loop, record)
        disagreement = _disagreement(loop, record, kept)
        loop.last_seen_at = now
    loop.actionable = not answers_missing_for(loop)
    session.add(loop)
    session.flush()

    session.add(
        FrictionEvidence(
            loop_id=loop.id,
            ticket_id=ticket.id,
            run_id=run_id,
            what_was_manual=record.what_was_manual,
            should_the_system_have_handled_it=record.should_the_system_have_handled_it,
            disagreement=disagreement,
            created_at=now,
        )
    )
    session.commit()
    session.refresh(loop)

    missing = answers_missing_for(loop)
    return {
        "ok": True,
        "loop_key": loop.loop_key,
        "loop": loop.loop,
        "ticket": ticket.external_id,
        "actionable": loop.actionable,
        "missing": missing,
    }
