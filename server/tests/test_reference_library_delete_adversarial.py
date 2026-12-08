"""Adversarial cases for deleting a source from the reference library.

`test_reference_library_delete.py` is the criteria's contract: one fully
populated source, deleted, with every child table emptied in an order SQLite
accepts. This file is the other half — the shapes that fall outside that one
fixture and that a delete written against it alone gets wrong:

* **Empty.** A source with no pass, no finding, no coverage and no link. 5 of
  154 live sources have never been read and 113 have zero findings, so the
  emptiest source is the *common* case, and a phase order that assumes rows
  exist (a `.one()`, a `max()` over nothing, a flush that never happens) fails
  here and nowhere else.
* **Repeated.** The same delete run twice, and two deletes in one session. The
  second call must answer `SurveyNotFound`, not an `AttributeError` on a row
  that is still in the identity map.
* **Pointed at from outside.** The criteria name one cross-source pointer
  (`survey_findings.replaced_by_id`). `survey_unknowns.resolving_evidence_id`
  is its sibling and has the same failure mode: a foreign key into a row this
  delete destroys, from a row it must keep.
* **Partly-null.** A DISPATCHED pass whose `carrier_ticket_id` is NULL — the
  column is nullable and `survey_support.running_pass` already builds one. The
  409 names the carrier, so an unguarded read of it turns a refusal the
  operator can act on into a 500 they cannot.
* **Plural.** Two DISPATCHED passes, two served workspaces, a card that is not
  pending. Each is a place where "the one row" is an assumption.

Nothing here restates a case the contract file already makes. Where a claim is
weaker than an assertion on exact wording (the refusal sentence, the count
labels), it is written as the defect it rules out, because no document pins the
prose and a test that pins unpinned prose is noise.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Ticket,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.survey_enums import (
    SurveyEpistemic,
    SurveyPassMode,
    SurveyPassStatus,
    SurveySourceKind,
    SurveySourceStatus,
    SurveyUnknownStatus,
)
from loregarden.models.domain.survey_tables import (
    SurveyEvidence,
    SurveyFinding,
    SurveyFindingEvidence,
    SurveyPass,
    SurveySource,
    SurveySourceWorkspace,
    SurveyUnknown,
)
from loregarden.services.reference_survey.delete import SourceIsReading, delete_source
from loregarden.services.reference_survey.errors import SurveyNotFound
from loregarden.services.reference_survey.library import library_list
from loregarden.services.reference_survey.passes import dispatched_pass
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select
from tests.survey_support import (
    build_world,
    populated_source,
    second_workspace,
    serve,
    write_tree,
)


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    """A session and a seeded world. In a fixture, not the test body: a broken
    setup must be an ERROR, which is not something a passing test can hide."""
    session = Session(isolated_db)
    world = build_world(session)
    yield session, world, tmp_path
    session.close()


def _bare_source(
    session: Session,
    world,
    name: str = "never-read",
    *,
    status: SurveySourceStatus = SurveySourceStatus.ACTIVE,
) -> SurveySource:
    """A source that serves a workspace and has nothing else recorded against
    it: no pass, no coverage, no finding, no unknown, no evidence, no link.

    This is the live shape `populated_source` cannot produce — 5 of 154 sources
    on 2026-11-02 had never been read.
    """
    source = SurveySource(
        workspace_id=world.workspace_id, kind=SurveySourceKind.REPO,
        url=f"https://github.com/acme/{name}", name=name, question="How do they gate?",
        queued_reason="test", status=status,
    )  # fmt: skip
    session.add(source)
    session.commit()
    serve(session, source, world.workspace_id)
    session.refresh(source)
    return source


# ───────────────────── empty · the source with nothing on it ─────────────────────


def test_a_source_that_has_never_been_read_deletes(ctx):
    """The common case, and the one the twelve-table fixture cannot express.

    A phase order built only against a full source can read a row that is not
    there — the first pass, the newest coverage entry, the finding a pointer
    names. Every one of those is an empty sequence here.
    """
    session, world, _tmp = ctx
    source = _bare_source(session, world)
    source_id = source.id

    delete_source(session, source_id)

    session.expire_all()
    assert session.get(SurveySource, source_id) is None
    assert (
        session.exec(
            select(SurveySourceWorkspace).where(SurveySourceWorkspace.source_id == source_id)
        ).all()
        == []
    ), "the row that makes a source answer a workspace goes with it"


def test_the_route_answers_zero_counts_for_a_source_with_nothing_recorded(
    client: TestClient, isolated_db
):
    """The counts are a report of what was destroyed, so an empty source must
    answer zeros — not omit the keys, and not 500 on a `max()` over nothing."""
    with Session(isolated_db) as session:
        world = build_world(session)
        source_id = _bare_source(session, world).id

    response = client.delete(f"/api/reference-library/{source_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    for key in ("passes", "findings", "unknowns", "coverage_entries"):
        assert body[key] == 0, f"{key} reported {body[key]} for a source with nothing recorded"
    with Session(isolated_db) as session:
        assert session.get(SurveySource, source_id) is None


def test_a_source_nobody_serves_still_deletes(ctx):
    """`survey_source_workspaces` can be empty too: dropping the last workspace
    leaves a source nothing serves. Phase 9 then deletes no rows, and a phase
    order that only flushes when it wrote something must still reach phase 12."""
    session, world, _tmp = ctx
    source = _bare_source(session, world, "unserved")
    for row in session.exec(
        select(SurveySourceWorkspace).where(SurveySourceWorkspace.source_id == source.id)
    ).all():
        session.delete(row)
    session.commit()
    source_id = source.id

    delete_source(session, source_id)

    assert session.get(SurveySource, source_id) is None


# ───────────────────── repeated · the same delete, twice ─────────────────────


def test_deleting_the_same_source_twice_is_a_not_found_and_not_a_crash(ctx, tmp_path):
    """Two operators on a 60s-stale list, or one operator who clicked twice
    through a dropped response. The second call answers the same way a source
    that never existed does.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "twice", {"a.py": "a"}))
    source_id = built.source.id

    delete_source(session, source_id)

    with pytest.raises(SurveyNotFound):
        delete_source(session, source_id)


def test_the_route_answers_404_to_the_second_delete_of_the_same_source(
    client: TestClient, isolated_db, tmp_path
):
    with Session(isolated_db) as session:
        world = build_world(session)
        source_id = populated_source(
            session, world, write_tree(tmp_path / "again", {"a.py": "a"})
        ).source.id

    assert client.delete(f"/api/reference-library/{source_id}").status_code == 200
    second = client.delete(f"/api/reference-library/{source_id}")
    assert second.status_code == 404, second.text


def test_two_sources_delete_in_sequence_through_one_session(ctx, tmp_path):
    """Order dependency: the first delete leaves expired objects and a used
    identity map behind, and the second must not read through them.

    The two sources share a world and an initiative name space but nothing else,
    so neither delete may disturb the other's rows.
    """
    session, world, _tmp = ctx
    first = populated_source(
        session, world, write_tree(tmp_path / "one", {"a.py": "a"}), name="one",
        url="https://github.com/acme/one",
    )  # fmt: skip
    second = populated_source(
        session, world, write_tree(tmp_path / "two", {"b.py": "b"}), name="two",
        url="https://github.com/acme/two",
    )  # fmt: skip

    delete_source(session, first.source.id)

    session.expire_all()
    assert session.get(SurveySource, second.source.id) is not None, (
        "deleting one source must leave the other whole"
    )
    assert session.get(SurveyPass, second.passes[0].id) is not None

    delete_source(session, second.source.id)

    session.expire_all()
    assert session.get(SurveySource, second.source.id) is None


# ──────────── pointed at from outside · the other cross-source pointer ────────────


def test_an_unknown_in_another_source_resolved_by_this_one_does_not_block_the_delete(ctx, tmp_path):
    """`survey_unknowns.resolving_evidence_id` is `replaced_by_id`'s sibling: a
    foreign key from a row that survives into a row that goes.

    The criteria name the finding pointer because it is the one inside the
    fixture. This one points the same way across sources and trips the same
    foreign-key check, in phase 6 rather than phase 5. Within one source it is
    harmless — unknowns go in phase 4, before their evidence in phase 6 — so a
    delete can pass the whole contract file and still raise here.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "cited", {"a.py": "a"}))
    other = populated_source(
        session, world, write_tree(tmp_path / "citing", {"b.py": "b"}), name="citing",
        url="https://github.com/acme/citing", link_initiative=False,
    )  # fmt: skip
    outside = SurveyUnknown(
        source_id=other.source.id, opened_by_pass_id=other.passes[0].id,
        question="Do they order the delete?", authority_required="their code",
        status=SurveyUnknownStatus.RESOLVED, resolution="They do, in a service.",
        resolving_evidence_id=built.evidence[1].id,
    )  # fmt: skip
    session.add(outside)
    session.commit()

    try:
        delete_source(session, built.source.id)
    except IntegrityError as exc:  # pragma: no cover - the failure is the message
        pytest.fail(f"a pointer from another source's unknown blocked the delete: {exc}")

    session.expire_all()
    survivor = session.get(SurveyUnknown, outside.id)
    assert survivor is not None, "an unknown in another source must survive this delete"
    assert survivor.resolving_evidence_id is None, (
        "the pointer at destroyed evidence must be cleared, not left dangling"
    )
    assert survivor.status is SurveyUnknownStatus.RESOLVED, (
        "clearing the pointer must not re-open another source's settled unknown"
    )


# ──────────── partly-null · a dispatched pass that names no carrier ────────────


def _dispatch(
    session: Session,
    source: SurveySource,
    *,
    ordinal: int,
    carrier_id: str | None,
    age: timedelta,
) -> SurveyPass:
    survey_pass = SurveyPass(
        source_id=source.id, ordinal=ordinal, mode=SurveyPassMode.CONTINUATION,
        question=source.question or "q", status=SurveyPassStatus.DISPATCHED,
        carrier_ticket_id=carrier_id, dispatched_at=utcnow() - age,
    )  # fmt: skip
    session.add(survey_pass)
    session.commit()
    session.refresh(survey_pass)
    return survey_pass


def test_a_dispatched_pass_with_no_carrier_ticket_still_refuses_readably(ctx, tmp_path):
    """`SurveyPass.carrier_ticket_id` is nullable, and `survey_support`'s own
    `running_pass` builds a DISPATCHED pass without one.

    The refusal names the carrier, so reading it unguarded turns a 409 the
    operator can act on into a 500 they cannot — on the one surface whose whole
    point (criterion 5) is being diagnosable.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "orphan", {"a.py": "a"}))
    _dispatch(session, built.source, ordinal=9, carrier_id=None, age=timedelta(hours=2))

    with pytest.raises(SourceIsReading) as refusal:
        delete_source(session, built.source.id)

    sentence = str(refusal.value)
    assert sentence.strip(), "a refusal with no sentence is not diagnosable"
    assert "None" not in sentence, (
        f"the missing carrier reached the operator as a literal: {sentence!r}"
    )
    assert "9" in sentence, "the pass ordinal is what identifies it when the carrier cannot"
    assert session.get(SurveySource, built.source.id) is not None


def test_the_route_answers_409_rather_than_500_when_the_carrier_is_missing(
    client: TestClient, isolated_db, tmp_path
):
    """The same shape across the route, where an unguarded read is a 500 and a
    500 on a delete is indistinguishable from a database that fell over."""
    with Session(isolated_db) as session:
        world = build_world(session)
        built = populated_source(session, world, write_tree(tmp_path / "orphan2", {"a.py": "a"}))
        source_id = built.source.id
        _dispatch(session, built.source, ordinal=9, carrier_id=None, age=timedelta(hours=2))

    response = client.delete(f"/api/reference-library/{source_id}")

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["reading_pass"]["ordinal"] == 9
    assert body["reading_pass"]["carrier_ticket_external_id"] is None, (
        "a carrier that does not exist is null, never the string 'None'"
    )
    assert body["detail"].strip() and "None" not in body["detail"]
    with Session(isolated_db) as session:
        assert session.get(SurveySource, source_id) is not None


# ───────────────── plural · two passes, two workspaces, a settled card ─────────────────


def test_two_dispatched_passes_refuse_on_the_same_one_every_time(ctx, tmp_path):
    """`dispatched_pass` returns one pass; which one must not depend on the row
    order SQLite happens to hand back.

    An operator who reads "pass 7" in the refusal, waits for pass 7 to finish
    and tries again should not then be told about pass 4. Determinism is the
    claim; the choice itself is the implementation's.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "busy", {"a.py": "a"}))
    carrier_id = built.passes[0].carrier_ticket_id
    _dispatch(session, built.source, ordinal=7, carrier_id=carrier_id, age=timedelta(hours=1))
    _dispatch(session, built.source, ordinal=4, carrier_id=carrier_id, age=timedelta(hours=5))

    chosen = {dispatched_pass(session, built.source.id).id for _ in range(3)}
    assert len(chosen) == 1, "the predicate picked a different pass on a repeated read"

    with pytest.raises(SourceIsReading) as first:
        delete_source(session, built.source.id)
    with pytest.raises(SourceIsReading) as second:
        delete_source(session, built.source.id)
    assert first.value.reading_pass.id == second.value.reading_pass.id
    assert first.value.reading_pass.id in chosen, (
        "the refusal and the library's own state column must name the same pass"
    )


def test_a_source_serving_several_workspaces_leaves_every_one_of_them(ctx, tmp_path):
    """Phase 9 deletes `survey_source_workspaces` for the source, not for one
    workspace: a `delete().where(source_id=..., workspace_id=...)` written from
    the single-workspace fixture leaves the source serving the others.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "shared", {"a.py": "a"}))
    other: Workspace = second_workspace(session, world)
    serve(session, built.source, other.id)
    assert (
        len(
            session.exec(
                select(SurveySourceWorkspace).where(
                    SurveySourceWorkspace.source_id == built.source.id
                )
            ).all()
        )
        == 2
    )

    delete_source(session, built.source.id)

    session.expire_all()
    assert (
        session.exec(
            select(SurveySourceWorkspace).where(SurveySourceWorkspace.source_id == built.source.id)
        ).all()
        == []
    )
    for slug in (world.workspace_slug, other.slug):
        listing = library_list(session, slug)
        assert built.source.id not in {row.id for row in listing.sources}, (
            f"the deleted source is still in {slug}'s library"
        )


def test_a_card_somebody_already_decided_is_left_exactly_as_they_left_it(ctx, tmp_path):
    """Criterion 4 withdraws a *pending* card. A settled one records a person's
    decision, and re-stamping it to IGNORED rewrites their history with the
    survey's name on it.
    """
    session, world, _tmp = ctx
    decided_at = utcnow() - timedelta(days=2)
    card = Approval(
        workspace_id=world.workspace_id, kind=ApprovalKind.HUMAN_ACTION, title="Admit decided",
        status=ApprovalStatus.APPROVED, resolved_by="operator", resolved_at=decided_at,
    )  # fmt: skip
    session.add(card)
    session.commit()
    built = populated_source(session, world, write_tree(tmp_path / "decided", {"a.py": "a"}))
    built.source.approval_id = card.id
    session.add(built.source)
    session.commit()
    session.expire_all()
    stored_resolved_at = session.get(Approval, card.id).resolved_at

    delete_source(session, built.source.id)

    session.expire_all()
    after = session.get(Approval, card.id)
    assert after is not None
    assert after.status is ApprovalStatus.APPROVED, "a decided card was re-settled by the delete"
    assert after.resolved_by == "operator"
    assert after.resolved_at == stored_resolved_at


# ───────────────── state · what the refusal leaves the operator ─────────────────


def test_a_source_refused_while_reading_deletes_once_the_pass_finishes(ctx, tmp_path):
    """The refusal is a state, not a verdict. The operator's next action is to
    wait, and the same call must then succeed — with nothing left over from the
    refused attempt.
    """
    session, world, _tmp = ctx
    built = populated_source(
        session, world, write_tree(tmp_path / "waiting", {"a.py": "a"}), reading=True
    )

    with pytest.raises(SourceIsReading):
        delete_source(session, built.source.id)

    built.reading_pass.status = SurveyPassStatus.FINISHED
    built.reading_pass.finished_at = utcnow()
    session.add(built.reading_pass)
    session.commit()
    assert dispatched_pass(session, built.source.id) is None

    delete_source(session, built.source.id)

    session.expire_all()
    assert session.get(SurveySource, built.source.id) is None
    assert (
        session.exec(select(SurveyPass).where(SurveyPass.source_id == built.source.id)).all() == []
    ), "the pass that caused the refusal goes with the rest"


def test_the_refused_source_is_still_offered_and_still_reads_as_reading(ctx, tmp_path):
    """After a refusal the list must be unchanged: the row is there, its state
    is Reading, and its counts are what they were. An operator who is told to
    wait and then finds an emptier row cannot tell a refusal from a half-delete.
    """
    session, world, _tmp = ctx
    built = populated_source(
        session, world, write_tree(tmp_path / "intact", {"a.py": "a"}), reading=True
    )
    before = next(
        row
        for row in library_list(session, world.workspace_slug).sources
        if row.id == built.source.id
    )

    with pytest.raises(SourceIsReading):
        delete_source(session, built.source.id)

    session.expire_all()
    after = next(
        row
        for row in library_list(session, world.workspace_slug).sources
        if row.id == built.source.id
    )
    assert after == before, "the refused delete changed the row the operator is looking at"
    assert after.passes and after.tickets, "the counts the modal shows are still there"


def test_evidence_of_a_source_being_read_is_not_touched_by_the_refusal(ctx, tmp_path):
    """Phase 0 refuses "before anything is written", and the cheapest way to get
    that wrong is to NULL the pointers of phase 1 first and refuse after.
    """
    session, world, _tmp = ctx
    built = populated_source(
        session, world, write_tree(tmp_path / "pointers", {"a.py": "a"}), reading=True
    )
    superseded = built.findings[0]
    assert superseded.replaced_by_id, "the fixture's superseded finding is the probe here"
    resolved = built.unknowns[1]
    assert resolved.resolving_evidence_id

    with pytest.raises(SourceIsReading):
        delete_source(session, built.source.id)

    session.expire_all()
    assert session.get(SurveyFinding, superseded.id).replaced_by_id is not None, (
        "phase 1 ran before the refusal, so the refusal is not free"
    )
    assert session.get(SurveyUnknown, resolved.id).resolving_evidence_id is not None


def test_the_carrier_ticket_of_the_refused_pass_is_not_touched(ctx, tmp_path):
    session, world, _tmp = ctx
    built = populated_source(
        session, world, write_tree(tmp_path / "carrier", {"a.py": "a"}), reading=True
    )
    carrier = session.get(Ticket, built.reading_pass.carrier_ticket_id)
    before = (carrier.state, carrier.title)

    with pytest.raises(SourceIsReading):
        delete_source(session, built.source.id)

    session.expire_all()
    after = session.get(Ticket, built.reading_pass.carrier_ticket_id)
    assert (after.state, after.title) == before


# ───────────── evidence · the rows the delete must not reach through ─────────────


def test_another_source_sharing_the_same_workspace_keeps_all_of_its_rows(ctx, tmp_path):
    """The scope is one source id. Every query in the twelve phases is a place
    to forget the `source_id` predicate and take the workspace's other sources
    with it — which the single-source fixture cannot notice.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "goes", {"a.py": "a"}))
    kept = populated_source(
        session, world, write_tree(tmp_path / "stays", {"b.py": "b"}), name="stays",
        url="https://github.com/acme/stays", link_initiative=False,
    )  # fmt: skip
    counts = {
        model.__name__: len(
            session.exec(select(model).where(model.source_id == kept.source.id)).all()
        )
        for model in (SurveyPass, SurveyEvidence, SurveyUnknown, SurveySourceWorkspace)
    }
    assert all(counts.values()), "the kept source must have rows, or this proves nothing"

    delete_source(session, built.source.id)

    session.expire_all()
    after = {
        model.__name__: len(
            session.exec(select(model).where(model.source_id == kept.source.id)).all()
        )
        for model in (SurveyPass, SurveyEvidence, SurveyUnknown, SurveySourceWorkspace)
    }
    assert after == counts
    assert session.get(SurveySource, kept.source.id) is not None


def test_evidence_shared_by_two_findings_of_the_source_goes_exactly_once(ctx, tmp_path):
    """`survey_finding_evidence` is a join table, so one evidence row can be
    cited twice. A phase that deletes per finding rather than per source can
    leave the second join row behind, or try to delete the evidence twice.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "shared-ev", {"a.py": "a"}))
    finding_ids = [f.id for f in built.findings]
    evidence_id = built.evidence[1].id
    session.add(
        SurveyFindingEvidence(finding_id=built.findings[0].id, evidence_id=built.evidence[1].id)
    )
    session.commit()

    delete_source(session, built.source.id)

    session.expire_all()
    assert (
        session.exec(
            select(SurveyFindingEvidence).where(
                col(SurveyFindingEvidence.finding_id).in_(finding_ids)
            )
        ).all()
        == []
    )
    assert session.get(SurveyEvidence, evidence_id) is None


def test_evidence_recorded_against_the_source_but_not_any_pass_goes_too(ctx, tmp_path):
    """`SurveyEvidence.pass_id` is nullable. Evidence reached through the
    source's passes is a different set from evidence belonging to the source,
    and only the second is the whole of it.
    """
    session, world, _tmp = ctx
    built = populated_source(session, world, write_tree(tmp_path / "passless", {"a.py": "a"}))
    source_id = built.source.id
    loose = SurveyEvidence(
        source_id=built.source.id, pass_id=None, epistemic=SurveyEpistemic.INFERRED,
        operation="read their README", result="they claim it gates", authority="their README",
    )  # fmt: skip
    session.add(loose)
    session.commit()

    delete_source(session, built.source.id)

    session.expire_all()
    assert (
        session.exec(select(SurveyEvidence).where(SurveyEvidence.source_id == source_id)).all()
        == []
    ), "evidence with no pass was reached through the passes and so was missed"
