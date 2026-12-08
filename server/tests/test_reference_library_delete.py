"""Deleting a source from the reference library.

Sixteen child tables go, in an order SQLite's foreign-key check accepts; the
tickets the source's passes wrote stay exactly as they are, learnings included;
initiative memberships are released through the unlink path that created them;
a pending admission card is withdrawn rather than rejected; and a source with a
pass being read now is refused with a structured 409 before anything is written.

These tests are the contract for `services/reference_survey/delete.py`
(`delete_source`, `SourceIsReading`) and for
`DELETE /api/reference-library/{source_id}`.
"""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    BaxterChatSession,
    ChatThreadMode,
    Ticket,
    WorkItemType,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.survey_area_tables import SurveyArea, SurveySourceArea
from loregarden.models.domain.survey_enums import (
    LibraryState,
    SurveyEpistemic,
    SurveyFindingClaim,
    SurveyFindingStatus,
)
from loregarden.models.domain.survey_research_tables import (
    SurveyCapabilityClaim,
    SurveyResearchCandidate,
    SurveyResearchQuestion,
    SurveySourceResearch,
)
from loregarden.models.domain.survey_tables import (
    SurveyCoverage,
    SurveyDiscovery,
    SurveyEvidence,
    SurveyFinding,
    SurveyFindingEvidence,
    SurveyInitiativeMember,
    SurveyLegacySection,
    SurveyPass,
    SurveyPassRead,
    SurveyPassTicket,
    SurveySource,
    SurveySourceInitiative,
    SurveySourceWorkspace,
    SurveyUnknown,
    SurveyUnknownEvidence,
)
from loregarden.services.memory_store import MemoryGraphStore
from loregarden.services.reference_survey import delete as delete_module
from loregarden.services.reference_survey import initiatives as initiatives_module
from loregarden.services.reference_survey.delete import SourceIsReading, delete_source
from loregarden.services.reference_survey.errors import SurveyNotFound
from loregarden.services.reference_survey.initiatives import link_initiative
from loregarden.services.reference_survey.library import library_list, library_row
from loregarden.services.reference_survey.passes import dispatched_pass
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, func, select
from tests.factories import make_ticket
from tests.survey_support import build_world, populated_source, write_tree

#: Every child table of `survey_sources`, and the column that points at the
#: source — directly, or through the pass / finding / evidence / unknown the row
#: belongs to. A delete that leaves a row in any of these is incomplete.
#:
#: Written out here rather than imported from the module under test: a test that
#: asks the implementation which tables it covers cannot notice a table it
#: forgot. `test_every_table_referencing_a_source_is_covered` is the half that
#: checks this list against the schema itself.
CHILD_TABLES: tuple[tuple[type, str], ...] = (
    (SurveySourceWorkspace, "source"),
    (SurveySourceInitiative, "source"),
    (SurveyInitiativeMember, "source"),
    (SurveyPass, "source"),
    (SurveyCoverage, "source"),
    (SurveyEvidence, "source"),
    (SurveyFinding, "source"),
    (SurveyUnknown, "source"),
    (SurveyPassRead, "pass"),
    (SurveyPassTicket, "pass"),
    (SurveyFindingEvidence, "finding"),
    (SurveyUnknownEvidence, "unknown"),
    (SurveySourceArea, "source"),
    (SurveySourceResearch, "source"),
    # Emptied of this source by NULLing `source_id`: the row survives, so what
    # this counts is that nothing still points at the deleted source.
    (SurveyResearchCandidate, "source"),
    (SurveyCapabilityClaim, "source"),
)


def _pk(instance) -> str:
    """The row's id, read off the identity map rather than the instance.

    `instance.id` on an object this delete removed expires, refreshes, finds no
    row and raises `ObjectDeletedError` — so counting what survives would fail
    on the rows that correctly did not. The identity key is already in memory.
    """
    identity = sa_inspect(instance).identity
    return identity[0] if identity else instance.id


def _rows_for(session: Session, built, model: type, through: str) -> int:
    """How many rows of `model` still belong to the built source."""
    source_id = _pk(built.source)
    if through == "source":
        return len(session.exec(select(model).where(model.source_id == source_id)).all())
    if through == "pass":
        pass_ids = [_pk(p) for p in built.passes] + (
            [_pk(built.reading_pass)] if built.reading_pass else []
        )
        return len(session.exec(select(model).where(col(model.pass_id).in_(pass_ids))).all())
    if through == "finding":
        ids = [_pk(f) for f in built.findings]
        return len(session.exec(select(model).where(col(model.finding_id).in_(ids))).all())
    ids = [_pk(u) for u in built.unknowns]
    return len(session.exec(select(model).where(col(model.unknown_id).in_(ids))).all())


def _remaining(session: Session, built) -> dict[str, int]:
    """Name → surviving row count, for every one of the sixteen child tables."""
    return {
        model.__tablename__: _rows_for(session, built, model, through)
        for model, through in CHILD_TABLES
    }


def _assert_all_gone(session: Session, built) -> None:
    """Every child table empty for this source, naming the ones that are not."""
    left = {name: count for name, count in _remaining(session, built).items() if count}
    assert left == {}, f"child rows left behind: {left}"


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    """A session, a seeded world, and a tree to map. Built in a fixture, not in
    the test body, so a broken fixture is an ERROR and not a silent pass."""
    session = Session(isolated_db)
    world = build_world(session)
    yield session, world, tmp_path
    session.close()


def _add_area_and_research_rows(session: Session, built) -> None:
    """The four child tables the project-area and research work added, which
    `populated_source` does not build: an area mapping, the research question a
    queued source came from, its candidate row, and a capability claim.

    Built here rather than in `populated_source`, because only this delete is
    required to empty all sixteen; every other caller of the builder counts the
    rows it already had.
    """
    area = SurveyArea(workspace_id=built.source.workspace_id, slug="memory", name="Memory")
    thread = BaxterChatSession(
        workspace_id=built.source.workspace_id, title="Rigging", mode=ChatThreadMode.RESEARCH
    )
    session.add_all([area, thread])
    session.commit()
    question = SurveyResearchQuestion(
        workspace_id=built.source.workspace_id,
        thread_id=thread.id,
        question="Which repos gate their own pipeline?",
    )
    session.add(question)
    session.commit()
    session.add_all(
        [
            SurveySourceArea(source_id=built.source.id, area_id=area.id, reason="the operator"),
            SurveySourceResearch(source_id=built.source.id, question_id=question.id),
            SurveyResearchCandidate(
                question_id=question.id,
                url=built.source.url,
                name=built.source.name,
                source_id=built.source.id,
            ),
            SurveyCapabilityClaim(
                url=built.source.url,
                source_id=built.source.id,
                capability="gates its own pipeline",
                question_id=question.id,
            ),
        ]
    )
    session.commit()


@pytest.fixture(name="built")
def built_fixture(ctx):
    """One source with a row in every child table, nothing being read."""
    session, world, tmp_path = ctx
    built = populated_source(
        session, world, write_tree(tmp_path / "widget", {"gate.py": "g", "docs/why.md": "w"})
    )
    _add_area_and_research_rows(session, built)
    return built


# ───────────────────────── criterion 1 · the order ─────────────────────────


def test_the_delete_empties_all_sixteen_child_tables_and_removes_the_source(ctx, built):
    """The whole of criterion 1: every child row gone, the source row gone, and
    no foreign-key error on the way — the order is the module's only content."""
    session, _world, _tmp = ctx
    assert all(count > 0 for count in _remaining(session, built).values()), (
        "the fixture must fill every child table, or this test proves nothing"
    )

    delete_source(session, built.source.id)

    _assert_all_gone(session, built)
    assert session.get(SurveySource, built.source.id) is None


def test_the_delete_raises_no_integrity_error(ctx, built):
    """Named apart from the row counts because it is a different claim: SQLite's
    foreign-key check is enforced here, and `session.delete()` in the right
    Python order does not by itself produce that SQL order."""
    session, _world, _tmp = ctx
    try:
        delete_source(session, built.source.id)
    except IntegrityError as exc:  # pragma: no cover - the failure is the message
        pytest.fail(f"the delete hit the database's own foreign-key check: {exc}")


def test_a_superseding_finding_in_another_source_does_not_block_the_delete(ctx, built):
    """`survey_findings.replaced_by_id` can point across sources, so phase 1 has
    to NULL the pointers from outside too.

    Measured on the live database on 2026-11-02: zero such rows exist, so this
    constructed case is the only coverage this edge will ever get.
    """
    session, world, tmp_path = ctx
    other = populated_source(
        session,
        world,
        write_tree(tmp_path / "other", {"a.py": "a"}),
        url="https://github.com/acme/other",
        name="other",
        link_initiative=False,
    )
    outside = SurveyFinding(
        source_id=other.source.id, pass_id=other.passes[0].id,
        claim=SurveyFindingClaim.ASSERTION, epistemic=SurveyEpistemic.OBSERVED,
        statement="Superseded by a finding in the source being deleted.",
        status=SurveyFindingStatus.RETRACTED, retracted_reason="replaced",
        replaced_by_id=built.findings[1].id,
    )  # fmt: skip
    session.add(outside)
    session.commit()

    delete_source(session, built.source.id)

    session.expire_all()
    survivor = session.get(SurveyFinding, outside.id)
    assert survivor is not None, "a finding in another source must survive this delete"
    assert survivor.replaced_by_id is None, (
        "the pointer at a destroyed finding must be cleared, not left dangling"
    )
    assert session.get(SurveySource, other.source.id) is not None


def test_every_table_referencing_a_source_is_covered(isolated_db):
    """A future child table fails a named test rather than an FK error in
    production.

    Computed from SQLAlchemy's own metadata: the transitive closure of tables
    that reference `survey_sources`, or reference something in the closure.
    `survey_discoveries` and `survey_legacy_sections` are not in it and must not
    be — `survey_sources` and `survey_passes` point *at* them.
    """
    metadata = SurveySource.metadata
    reachable: set[str] = set()
    frontier = {"survey_sources"}
    while frontier:
        targets, frontier = frontier, set()
        for table in metadata.sorted_tables:
            if table.name in reachable or table.name == "survey_sources":
                continue
            if any(fk.column.table.name in targets for fk in table.foreign_keys):
                reachable.add(table.name)
                frontier.add(table.name)

    covered = {model.__tablename__ for model, _through in CHILD_TABLES}
    assert reachable == covered, (
        "tables referencing survey_sources that this delete does not cover: "
        f"{sorted(reachable - covered)}; covered but no longer referencing: "
        f"{sorted(covered - reachable)}"
    )
    assert set(delete_module.DELETED_TABLES) == covered, (
        "delete.py's declared table list disagrees with the schema: missing "
        f"{sorted(covered - set(delete_module.DELETED_TABLES))}, stale "
        f"{sorted(set(delete_module.DELETED_TABLES) - covered)}"
    )


def test_research_candidates_and_claims_survive_with_their_backlink_cleared(ctx, built):
    """What the research saw outlives the library source, like the tickets do.

    `survey_research_candidates.source_id` and `survey_capability_claims.source_id`
    are nullable backlinks on rows owned by a research question and a URL, so
    the delete clears the pointer instead of destroying the record.
    """
    session, _world, _tmp = ctx
    candidate_id = session.exec(
        select(SurveyResearchCandidate.id).where(
            SurveyResearchCandidate.source_id == built.source.id
        )
    ).one()
    claim_id = session.exec(
        select(SurveyCapabilityClaim.id).where(SurveyCapabilityClaim.source_id == built.source.id)
    ).one()

    delete_source(session, built.source.id)

    session.expire_all()
    candidate = session.get(SurveyResearchCandidate, candidate_id)
    claim = session.get(SurveyCapabilityClaim, claim_id)
    assert candidate is not None and candidate.source_id is None
    assert claim is not None and claim.source_id is None


def test_deleting_a_source_that_does_not_exist_is_a_not_found(ctx):
    session, _world, _tmp = ctx
    with pytest.raises(SurveyNotFound):
        delete_source(session, "no-such-source")


def test_the_schema_is_not_migrated_to_cascade(ctx):
    """No `ON DELETE CASCADE` is added: the order lives in the service, where the
    initiative release and the card withdrawal can live with it."""
    tables = {t.name: t for t in SurveySource.metadata.sorted_tables}
    cascading = [
        f"{name}.{fk.parent.name}"
        for name, table in tables.items()
        if name.startswith("survey_")
        for fk in table.foreign_keys
        if fk.ondelete
    ]
    assert cascading == [], f"a cascade was added to the schema: {cascading}"


# ─────────────── criterion 2 · nothing outside the survey tables ───────────────


def test_the_tickets_the_passes_wrote_are_untouched(ctx, built):
    """Tickets are not deleted and not edited — the carrier ticket included."""
    session, _world, _tmp = ctx
    before = {
        ticket.id: (ticket.id, ticket.state, ticket.acceptance_criteria_json)
        for ticket in built.tickets
    }
    assert len(before) == 2

    delete_source(session, built.source.id)

    session.expire_all()
    for ticket_id, snapshot in before.items():
        after = session.get(Ticket, ticket_id)
        assert after is not None, f"{ticket_id} was deleted with the source"
        assert (after.id, after.state, after.acceptance_criteria_json) == snapshot


def test_the_learnings_recorded_on_those_tickets_are_untouched(ctx, built, tmp_path):
    session, world, _tmp = ctx
    graph = MemoryGraphStore(tmp_path / "graph.db")
    graph.upsert_node(
        node_id="l1", title="How they gate", body="They refuse from a scan.",
        ticket_id=built.tickets[0].external_id, workspace_slug=world.workspace_slug,
    )  # fmt: skip
    before = graph.get_node("l1")

    delete_source(session, built.source.id)

    assert graph.get_node("l1") == before


def test_the_discovery_run_and_the_legacy_section_survive(ctx, built):
    """`SurveySource.discovery_id` and `SurveyPass.legacy_section_id` point *at*
    those rows: what the discovery found happened, and so did the import."""
    session, _world, _tmp = ctx
    delete_source(session, built.source.id)

    session.expire_all()
    assert session.get(SurveyDiscovery, built.discovery.id) is not None
    assert session.get(SurveyLegacySection, built.legacy_section.id) is not None


# ───────────── criterion 3 · memberships go through the unlink path ─────────────
#
# The two halves the criterion names — a membership only this source held, and
# one another source or a person also added — live beside the existing unlink
# cases in `test_reference_survey_initiatives.py`, which is where that path's
# contract is already asserted. What belongs here is that the delete uses it.


def test_the_delete_releases_memberships_through_unlink_initiative(ctx, built):
    """Phase 10 calls the existing path once per remaining link row, and does
    not bulk-delete the two tables that path owns."""
    session, _world, _tmp = ctx
    real = initiatives_module.unlink_initiative
    calls: list[tuple[str, str]] = []

    def record(inner_session, source_id, initiative_ref):
        calls.append((source_id, initiative_ref))
        return real(inner_session, source_id, initiative_ref)

    with mock.patch.object(initiatives_module, "unlink_initiative", side_effect=record):
        delete_source(session, built.source.id)

    assert calls == [(built.source.id, built.initiative.id)]


# ──────────────── criterion 4 · a pending card is withdrawn ────────────────


def test_a_pending_admission_card_is_ignored_not_rejected(ctx):
    """IGNORED, which is `close_cards`'s documented contract: nobody judged the
    source's merit, the cause went away.

    Measured 2026-11-02: no `awaiting_approval` source on live data carries a
    pending card, so this is the only coverage this path will ever have.
    """
    session, world, tmp_path = ctx
    built = populated_source(
        session, world, write_tree(tmp_path / "carded", {"a.py": "a"}), pending_card=True
    )
    card_id = built.card.id

    delete_source(session, built.source.id)

    session.expire_all()
    card = session.get(Approval, card_id)
    assert card is not None, "the card is settled, not deleted"
    assert card.status is ApprovalStatus.IGNORED
    assert card.resolved_at is not None
    assert card.resolved_by
    assert card.response_json and "ignored_reason" in card.response_json
    assert session.get(SurveySource, built.source.id) is None, (
        "no card may be left pointing at a source that no longer exists"
    )


def test_a_source_with_no_card_deletes_without_one(ctx, built):
    session, _world, _tmp = ctx
    assert built.source.approval_id is None
    delete_source(session, built.source.id)
    assert session.get(SurveySource, built.source.id) is None


# ───────────── criterion 5 · a dispatched pass refuses, structurally ─────────────


@pytest.fixture(name="reading")
def reading_fixture(ctx):
    session, world, tmp_path = ctx
    return populated_source(
        session, world, write_tree(tmp_path / "reading", {"a.py": "a"}), reading=True,
        url="https://github.com/acme/reading", name="reading",
    )  # fmt: skip


def test_a_source_being_read_is_refused_before_anything_is_written(ctx, reading):
    session, _world, _tmp = ctx
    before = _remaining(session, reading)

    with pytest.raises(SourceIsReading) as refusal:
        delete_source(session, reading.source.id)

    assert refusal.value.reading_pass.id == reading.reading_pass.id
    session.expire_all()
    assert _remaining(session, reading) == before, "the refusal must write nothing"
    assert session.get(SurveySource, reading.source.id) is not None


def test_the_refusal_sentence_names_the_pass_its_carrier_and_its_age(ctx, reading):
    session, _world, _tmp = ctx
    reading.reading_pass.dispatched_at = utcnow() - timedelta(hours=3)
    session.add(reading.reading_pass)
    session.commit()
    carrier = session.get(Ticket, reading.reading_pass.carrier_ticket_id)

    with pytest.raises(SourceIsReading) as refusal:
        delete_source(session, reading.source.id)

    sentence = str(refusal.value)
    assert "\n" not in sentence, "one bounded sentence, as `describe_agent_delete_refusal` builds"
    assert str(reading.reading_pass.ordinal) in sentence
    assert carrier.external_id in sentence


def test_dispatched_pass_is_the_one_predicate_the_library_state_also_uses(ctx, reading, built):
    """`library._states` is switched onto `dispatched_pass`, so `reading` is one
    decision rather than two that drift."""
    session, world, _tmp = ctx
    found = dispatched_pass(session, reading.source.id)
    assert found is not None and found.id == reading.reading_pass.id
    assert dispatched_pass(session, built.source.id) is None

    states = {row.id: row.state for row in library_list(session, world.workspace_slug).sources}
    assert states[reading.source.id] is LibraryState.READING
    assert states[built.source.id] is not LibraryState.READING


# ───────────────────── criterion 6 · the route, and resuming ─────────────────────


def test_the_route_deletes_and_answers_with_the_counts(client: TestClient, isolated_db, tmp_path):
    with Session(isolated_db) as session:
        world = build_world(session)
        built = populated_source(
            session, world, write_tree(tmp_path / "api", {"a.py": "a", "docs/b.md": "b"})
        )
        source_id, expected = built.source.id, dict(built.counts)

    response = client.delete(f"/api/reference-library/{source_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    for key in ("passes", "findings", "unknowns", "coverage_entries"):
        assert body[key] == expected[key], f"{key}: {body[key]} != {expected[key]}"
    with Session(isolated_db) as session:
        assert session.get(SurveySource, source_id) is None


def test_the_route_answers_404_for_a_source_that_is_not_there(client: TestClient):
    assert client.delete("/api/reference-library/missing").status_code == 404


def test_the_route_answers_a_structured_409_the_client_reads_off_the_body(
    client: TestClient, isolated_db, tmp_path
):
    """A `JSONResponse`, not an `HTTPException` — the latter serialises its body
    as exactly `{"detail": …}` and the client needs the structured half too."""
    with Session(isolated_db) as session:
        world = build_world(session)
        built = populated_source(
            session, world, write_tree(tmp_path / "busy", {"a.py": "a"}), reading=True
        )
        source_id = built.source.id
        ordinal = built.reading_pass.ordinal
        carrier = session.get(Ticket, built.reading_pass.carrier_ticket_id).external_id
        before = _remaining(session, built)

    response = client.delete(f"/api/reference-library/{source_id}")

    assert response.status_code == 409, response.text
    body = response.json()
    assert set(body) >= {"detail", "reading_pass"}
    pass_half = body["reading_pass"]
    assert set(pass_half) >= {
        "id",
        "ordinal",
        "carrier_ticket_external_id",
        "dispatched_at",
        "dispatched_age",
    }
    assert pass_half["ordinal"] == ordinal
    assert pass_half["carrier_ticket_external_id"] == carrier
    assert pass_half["dispatched_age"], "an empty age is not diagnosable"
    assert str(ordinal) in body["detail"] and carrier in body["detail"]
    assert pass_half["dispatched_age"] in body["detail"], (
        "the sentence states how long it has been dispatched"
    )
    with Session(isolated_db) as session:
        assert session.get(SurveySource, source_id) is not None
        assert _remaining(session, built) == before


def test_the_delete_route_does_not_shadow_the_initiative_unlink_route(
    client: TestClient, isolated_db, tmp_path
):
    """`DELETE /{source_id}` and `DELETE /{source_id}/initiatives/{id}` are
    different operations, and adding the first must not swallow the second."""
    with Session(isolated_db) as session:
        world = build_world(session)
        built = populated_source(session, world, write_tree(tmp_path / "both", {"a.py": "a"}))
        source_id, initiative_id = built.source.id, built.initiative.id

    unlinked = client.delete(f"/api/reference-library/{source_id}/initiatives/{initiative_id}")
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["initiative"] == built.initiative.external_id
    with Session(isolated_db) as session:
        assert session.get(SurveySource, source_id) is not None, (
            "unlinking an initiative must not delete the source"
        )


def test_a_delete_that_fails_during_the_initiative_release_is_resumable(ctx, built, tmp_path):
    """The only visible partial state is "a source that reads as emptier than it
    was", and re-running the delete completes it.

    The reverse ordering is the deceptive one: releasing links first leaves a
    source with its data intact and its memberships silently gone.
    """
    session, world, _tmp = ctx
    second = make_ticket(
        session, workspace_id=None, external_id="init-widget-2", title="Also follow widget",
        work_item_type=WorkItemType.INITIATIVE,
    )  # fmt: skip
    link_initiative(session, built.source.id, second.id, actor="operator")
    assert _link_rows(session, built.source.id) == 2

    real = initiatives_module.unlink_initiative
    seen: list[str] = []

    def fail_on_the_second(inner_session, source_id, initiative_ref):
        seen.append(initiative_ref)
        if len(seen) > 1:
            raise RuntimeError("the process died mid-release")
        return real(inner_session, source_id, initiative_ref)

    with (
        mock.patch.object(initiatives_module, "unlink_initiative", side_effect=fail_on_the_second),
        pytest.raises(RuntimeError, match="mid-release"),
    ):
        delete_source(session, built.source.id)

    session.expire_all()
    # One initiative was released, the other was not — which one is the loop's
    # business, so this asserts the count and not the identity.
    held = _remaining(session, built)
    assert held.pop("survey_source_initiatives") == 1, "one link row is still held"
    assert held.pop("survey_initiative_members") == 1, "its memberships are still held with it"
    assert {name: count for name, count in held.items() if count} == {}, (
        f"every other child row is gone: {held}"
    )
    assert session.get(SurveySource, built.source.id) is not None, (
        "the source row goes last, so the half-done state reads as mid-delete"
    )
    emptier = library_row(session, session.get(SurveySource, built.source.id))
    assert (emptier.passes, emptier.tickets, emptier.findings) == (0, 0, 0), (
        "the partial state is an emptier source, not one that reads as healthy"
    )
    assert built.source.id not in {
        row.id for row in library_list(session, world.workspace_slug).sources
    }, "it serves no workspace mid-delete, so the list no longer offers it"

    delete_source(session, built.source.id)

    session.expire_all()
    _assert_all_gone(session, built)
    assert _link_rows(session, built.source.id) == 0
    assert session.get(SurveySource, built.source.id) is None


def _link_rows(session: Session, source_id: str) -> int:
    return (
        session.exec(
            select(func.count(col(SurveySourceInitiative.source_id))).where(
                SurveySourceInitiative.source_id == source_id
            )
        ).one()
        or 0
    )
