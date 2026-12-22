"""Identity is the LOOP — not the ticket, not the run — and merging appends evidence.

Ticket `lg-carry-product-828` · spec `b2c65b12` F5 (acceptance criterion 6).

This is the requirement the whole ticket rests on: AC1 says filing creates no
ticket, AC6 says the same loop recurs across runs, and AC2 groups by an owner
workspace that need not be the filing ticket's. Three criteria put the identity
on the loop, so every count downstream is wrong if the key is.

What this suite holds, in one line each:

- the key is `claim_slug` of the whitespace-normalized name, IMPORTED and not
  copied, so it keeps the digest that stops two statements becoming one;
- normalization is whitespace and nothing else: case and punctuation are
  significant, and a reworded loop is a new loop (accepted, not worked around);
- two filings of one loop from different runs on different tickets are ONE loop
  row and TWO evidence rows;
- the first filing sets the loop; a later one appends evidence, advances
  `last_seen_at`, and records any disagreement on its OWN row;
- the one amendment: a later filing may FILL a blank judge or metric, never
  change a set value.
"""

from __future__ import annotations

import hashlib

import pytest
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.friction_enums import FrictionExit, FrictionRole
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.services.asserted_not_proven.record import claim_slug
from loregarden.services.friction.record import loop_key_for
from sqlmodel import Session, col, select
from tests.friction_helpers import (  # noqa: F401 - fixtures by name
    initiative_fixture,
    leaf,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    ticket_fixture,
    workspace_fixture,
)
from tests.test_friction_record import evidence, file_friction, loops

REAPER_LOWER = "the reaper keeps dirty checkouts"
REAPER_SHOUT = "The reaper keeps dirty checkouts!"


def rows_for(session: Session, loop: FrictionLoop) -> list[FrictionEvidence]:
    return list(
        session.exec(
            select(FrictionEvidence)
            .where(FrictionEvidence.loop_id == loop.id)
            .order_by(col(FrictionEvidence.created_at).asc())
        ).all()
    )


# =========================================================================== #
# The key itself (D2)
# =========================================================================== #


def test_the_key_is_the_imported_slug_of_the_normalized_name():
    """F5.6 / AC6. `claim_slug` is IMPORTED, so this is an equality, not a re-derivation.

    Written as `loop_key_for(x) == claim_slug(normalized)` rather than against a
    literal: a literal would pin today's digest length and pass a local copy
    that happens to agree, which is exactly the fork the criterion forbids.
    """
    loop = "  the reaper   keeps dirty\tcheckouts  "

    assert loop_key_for(loop) == claim_slug("the reaper keeps dirty checkouts")


def test_the_key_carries_a_digest_of_the_WHOLE_name_not_a_truncation():
    """AC6. A truncating key makes every long statement the same statement.

    The failure mode the criterion names: "a folding or truncating key merges
    unrelated loops and the first write always looks right". Two names that
    share their first sixty characters and differ afterwards must not collide,
    and the readable prefix alone cannot tell them apart — only the digest can.
    """
    shared = "the orchestrator commits the entire working tree at a stage boundary"
    one = f"{shared} including unrelated work"
    two = f"{shared} including the sibling ticket's work"

    assert one[:60] == two[:60], "the fixture no longer exercises a shared prefix"
    assert loop_key_for(one) != loop_key_for(two)
    assert loop_key_for(one).endswith(hashlib.sha256(one.encode("utf-8")).hexdigest()[:12])


def test_the_key_is_url_safe_by_construction():
    """F8's premise: the key is a path segment in the evidence endpoint.

    If the slug ever stops replacing everything outside `[a-z0-9-]`, the
    endpoint needs encoding that nothing writes, and a loop silently 404s.
    """
    key = loop_key_for("The reaper / keeps ../dirty checkouts?  now")

    assert set(key) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")


def test_case_and_punctuation_are_significant(db_session, ticket):
    """F5.2 / AC6. Two loops, stated: the spec's own two example strings.

    This is the test that fails if anyone adds the "obvious" improvement —
    casefolding, stripping punctuation, stemming, or a fuzzy match. An
    over-counted loop is visible to the operator; an under-counted one is not.
    """
    assert loop_key_for(REAPER_LOWER) != loop_key_for(REAPER_SHOUT)

    file_friction(db_session, ticket, loop=REAPER_LOWER)
    file_friction(db_session, ticket, loop=REAPER_SHOUT)

    assert len(loops(db_session)) == 2
    assert len(evidence(db_session)) == 2


def test_only_whitespace_is_normalized(db_session, ticket):
    """F5.3. Collapsed runs and stripped ends, and nothing else.

    The pair with the test above: together they pin normalization to exactly
    one transformation. Either alone admits a build that does more or less.
    """
    assert loop_key_for("  carry   context  ") == loop_key_for("carry context")

    file_friction(db_session, ticket, loop="  carry   context between the stages  ")
    file_friction(db_session, ticket, loop="carry context between the stages")

    assert len(loops(db_session)) == 1
    assert len(evidence(db_session)) == 2


# =========================================================================== #
# F5.1 / F5.5 — one loop, many filings
# =========================================================================== #


def test_two_filings_from_different_runs_on_different_tickets_are_one_loop(
    db_session, workspace, milestone, ticket
):
    """F5.1 / AC6. The criterion verbatim: ONE loop row, TWO evidence rows.

    Different tickets AND different runs, because an implementation keyed on
    either would pass a test that varied only the other. The loop's own name is
    unchanged, which is the only thing identity may depend on.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-2", title="Another ticket")

    file_friction(db_session, ticket, run_id="run_aaaaaa")
    file_friction(db_session, second, run_id="run_bbbbbb")

    [loop] = loops(db_session)
    rows = rows_for(db_session, loop)
    assert len(rows) == 2
    assert {row.ticket_id for row in rows} == {ticket.id, second.id}
    assert {row.run_id for row in rows} == {"run_aaaaaa", "run_bbbbbb"}


def test_a_second_insert_of_one_key_returns_the_existing_loop(db_session, ticket):
    """F5.5. Insert-or-get, not insert-or-raise: a recurrence is the normal path.

    A service that lets the unique index raise turns the SECOND filing of every
    loop — the filing that proves it recurs — into a failed tool call.
    """
    first = file_friction(db_session, ticket)
    second = file_friction(db_session, ticket)

    assert first["loop_key"] == second["loop_key"]
    assert len(loops(db_session)) == 1


def test_the_loop_key_column_refuses_a_duplicate_at_the_database(db_session, ticket):
    """F5.5 / AC6. The unique index is the whole concurrency fix, so assert the index.

    Asserted against the database rather than the model's declaration: a
    `unique=True` that never reached a migration leaves the model looking right
    and two rows in the table. SQLite has one writer, and this index plus
    insert-or-get is what the spec says replaces a lock.
    """
    file_friction(db_session, ticket)
    [existing] = loops(db_session)

    db_session.add(
        FrictionLoop(
            loop_key=existing.loop_key,
            loop=existing.loop,
            role=existing.role,
            proposed_exit=existing.proposed_exit,
            proposed_owner_workspace=existing.proposed_owner_workspace,
            first_seen_at=utcnow(),
            last_seen_at=utcnow(),
        )
    )
    with pytest.raises(Exception) as excinfo:  # noqa: PT011 - the driver's IntegrityError
        db_session.commit()
    db_session.rollback()

    assert "unique" in str(excinfo.value).lower()


# =========================================================================== #
# F5.4 — what a later filing may and may not change
# =========================================================================== #


def test_a_later_filing_leaves_the_loop_s_fields_alone_and_advances_last_seen(
    db_session, workspace, milestone, ticket
):
    """F5.4 / AC6. The first filing sets the loop; a later one appends evidence.

    `last_seen_at` is the exception, and it is also a tie-break in the roll-up's
    loop ordering (F7.3) — a build that never advances it makes that ordering
    silently constant.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-3")
    file_friction(db_session, ticket)
    [loop] = loops(db_session)
    first_seen, last_seen = loop.first_seen_at, loop.last_seen_at

    file_friction(
        db_session,
        second,
        role="stand_in",
        proposed_exit="new_skill",
        what_was_manual="wrote the migration module by hand when the stage stopped",
    )

    db_session.refresh(loop)
    assert loop.role == FrictionRole.RETRY, "the first filing's role still stands"
    assert loop.proposed_exit == FrictionExit.MECHANICAL_CHECK
    assert loop.first_seen_at == first_seen
    assert loop.last_seen_at >= last_seen
    assert len(loops(db_session)) == 1


def test_a_disagreeing_later_filing_records_it_on_its_own_evidence_row(
    db_session, workspace, milestone, ticket, other_workspace
):
    """F5.4 / AC6. Not dropped, not an overwrite: stored on the row that disagreed.

    Two wrong builds die here. One drops the later filing's differing values and
    the disagreement is unrecoverable; the other rewrites the loop and the row
    becomes last-writer-wins, which is the quiet way a count starts lying. The
    disagreement must NAME the differing fields, so a reader of the evidence
    disclosure can see what the second run thought.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-4")
    file_friction(db_session, ticket)

    file_friction(
        db_session,
        second,
        role="stand_in",
        proposed_exit="new_skill",
        proposed_owner_workspace=other_workspace.slug,
    )

    [loop] = loops(db_session)
    first, later = rows_for(db_session, loop)
    assert first.disagreement == "", "the first filing disagrees with nothing"
    assert later.disagreement, "the later filing's differing fields were dropped"
    for field in ("role", "proposed_exit", "proposed_owner_workspace"):
        assert field in later.disagreement
    for value in ("stand_in", "new_skill", other_workspace.slug):
        assert value in later.disagreement, "the disagreement names the field but not the value"
    assert loop.proposed_owner_workspace == "loregarden"


def test_an_agreeing_later_filing_records_no_disagreement(db_session, workspace, milestone, ticket):
    """F5.4's other half, and the mutant the test above cannot see.

    A build that stamps every later evidence row with a disagreement passes the
    assertion that one is non-empty. Then the restraint is gone: the
    disclosure shows a disagreement on every recurrence of every loop, and the
    one thing it is meant to mark stops meaning anything.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-5")
    file_friction(db_session, ticket)
    file_friction(db_session, second)

    [loop] = loops(db_session)
    assert [row.disagreement for row in rows_for(db_session, loop)] == ["", ""]


def test_a_later_filing_fills_a_blank_answer_and_recomputes_actionable(
    db_session, workspace, milestone, ticket
):
    """F5.4's amendment. Without it, a loop whose first filing was incomplete
    stays incomplete forever and AC5's signal is unrepairable.

    The roll-up is asserted too, not just the row: filling the blank has to move
    the loop out of `incomplete` and into a group, which is the whole point.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-6")
    file_friction(db_session, ticket, improvement_metric=None)
    [loop] = loops(db_session)
    assert loop.actionable is False

    result = file_friction(
        db_session, second, improvement_metric="stage boundaries that rerun a passed gate"
    )

    db_session.refresh(loop)
    assert result["actionable"] is True
    assert result["missing"] == []
    assert loop.improvement_metric == "stage boundaries that rerun a passed gate"
    assert loop.actionable is True


def test_a_later_filing_cannot_change_an_answer_the_loop_already_has(
    db_session, workspace, milestone, ticket
):
    """F5.4. "May only fill a blank, never change a set value."

    The pair with the test above: a build that simply copies the later filing's
    judge and metric onto the loop passes that one and makes the loop row
    last-writer-wins. Neither assertion alone pins the rule.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-7")
    file_friction(db_session, ticket)
    [loop] = loops(db_session)
    original = loop.improvement_metric

    file_friction(db_session, second, improvement_metric="a different number entirely")

    db_session.refresh(loop)
    assert loop.improvement_metric == original
    later = rows_for(db_session, loop)[-1]
    assert "improvement_metric" in later.disagreement, (
        "a differing answer is a disagreement, not a silent drop"
    )


def test_a_later_filing_fills_a_blank_judge_and_records_no_disagreement(
    db_session, workspace, milestone, ticket
):
    """The judge is the other half of F5.4's amendment, and filling it is a repair."""
    second = leaf(db_session, workspace, milestone, "lg-friction-t-8")
    file_friction(db_session, ticket, outside_judge=None)
    [loop] = loops(db_session)
    assert loop.actionable is False

    result = file_friction(db_session, second, outside_judge="the merge queue's receipts")

    db_session.refresh(loop)
    assert result["actionable"] is True
    assert loop.outside_judge == "the merge queue's receipts"
    assert rows_for(db_session, loop)[-1].disagreement == ""


def test_a_later_filing_cannot_change_the_judge_the_loop_already_has(
    db_session, workspace, milestone, ticket
):
    second = leaf(db_session, workspace, milestone, "lg-friction-t-9")
    file_friction(db_session, ticket)
    [loop] = loops(db_session)
    original = loop.outside_judge

    file_friction(db_session, second, outside_judge="somebody else entirely")

    db_session.refresh(loop)
    assert loop.outside_judge == original
    assert rows_for(db_session, loop)[-1].disagreement == "outside_judge: somebody else entirely"


def test_a_run_id_the_control_plane_does_not_know_is_stored_not_refused(db_session, ticket):
    """F6's list is CLOSED: anything not on R1-R8 is stored.

    `run_id` is not on it, and must not be — a filing from a chat turn or a
    stage whose run row has not been written yet would be refused, which is a
    refusal AC1 does not ask for.
    """
    result = file_friction(db_session, ticket, run_id="run_zzzzzz")

    assert result["actionable"] is True
    assert rows_for(db_session, loops(db_session)[0])[0].run_id == "run_zzzzzz"
