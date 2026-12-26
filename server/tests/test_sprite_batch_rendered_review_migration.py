"""The sprite-batch visual review declares a rendered review, and its stuck tickets get it."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.db.versions.sprite_batch_reviews_rendered_assets import (
    DRAFT,
    EDITOR_SENTENCE,
    RECORD_SENTENCE,
    STAGE,
    TEMPLATE,
    m_sprite_batch_reviews_rendered_assets,
)
from loregarden.models.domain import (
    StudioWorkflow,
    TicketState,
    VisualReviewSurface,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkflowTemplateVersion,
    Workspace,
)
from loregarden.services.visual_qa_result import stage_review_surface
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, select
from tests.factories import make_workspace
from tests.template_move_helpers import instance_of, ticket_on

BRIEF = f"Judge the drafts, not the app. {EDITOR_SENTENCE} Answer five questions per character."
DONE = {"brief": "done", "generate": "done", "check": "done", STAGE: "blocked"}


def _stages(brief: str = BRIEF) -> list[dict]:
    keys = ["brief", "generate", "check", STAGE, "approval", "done"]
    stages = [
        WorkflowStageDef(key=key, name=key.title(), order=order, terminal=key == "done")
        for order, key in enumerate(keys, start=1)
    ]
    review = next(stage for stage in stages if stage.key == STAGE)
    review.agent_id = VISUAL_QA_AGENT_ID
    review.stage_brief = brief
    # Stored as a template authored before the field existed: no review_surface key.
    return [stage.model_dump(mode="json", exclude={"review_surface"}) for stage in stages]


@pytest.fixture
def sprites(db_session: Session) -> Workspace:
    # The seed ships this slug already declaring the rendered review; the
    # migration's subject is the Studio-made row a live database holds instead,
    # so the shipped row is reshaped into it (other seeded rows reference its id).
    row = db_session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == TEMPLATE)).one()
    assert row.built_in
    for version in db_session.exec(
        select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == row.id)
    ).all():
        db_session.delete(version)
    row.name = "Sprite batch"
    row.stages_json = json.dumps(_stages())
    row.transitions_json = "[]"
    row.source_path = f"studio:{DRAFT}"
    row.built_in = False
    row.version = 3
    db_session.add(row)
    db_session.commit()
    db_session.add(
        StudioWorkflow(
            slug=DRAFT,
            name="Sprite batch",
            stages_json=json.dumps(_stages()),
            published_template_id=row.id,
        )
    )
    workspace = make_workspace(db_session, slug="spritepen")
    workspace.workflow_template_id = row.id
    db_session.add(workspace)
    db_session.commit()
    return workspace


def _migrate(isolated_db, session: Session) -> None:
    session.commit()
    with isolated_db.begin() as conn:
        m_sprite_batch_reviews_rendered_assets(conn)
    session.expire_all()


def _row(session: Session) -> WorkflowTemplate:
    return session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == TEMPLATE)).one()


def _review(stages_json: str) -> dict:
    return next(stage for stage in json.loads(stages_json) if stage["key"] == STAGE)


def test_one_snapshotted_version_however_often_it_runs(
    isolated_db, db_session: Session, sprites: Workspace
):
    _migrate(isolated_db, db_session)
    _migrate(isolated_db, db_session)

    row = _row(db_session)
    assert row.version == 4
    review = _review(row.stages_json)
    assert review["review_surface"] == VisualReviewSurface.RENDERED_ASSET
    assert EDITOR_SENTENCE not in review["stage_brief"]
    assert review["stage_brief"] == BRIEF.replace(EDITOR_SENTENCE, RECORD_SENTENCE)
    snapshot = db_session.exec(
        select(WorkflowTemplateVersion).where(
            WorkflowTemplateVersion.template_id == row.id, WorkflowTemplateVersion.version == 4
        )
    ).one()
    assert json.loads(snapshot.snapshot_json)["stages_json"] == row.stages_json


def test_the_studio_draft_carries_the_same_change(
    isolated_db, db_session: Session, sprites: Workspace
):
    """Publish builds the template from the draft; a stale draft would undo this."""
    _migrate(isolated_db, db_session)

    draft = db_session.exec(select(StudioWorkflow).where(StudioWorkflow.slug == DRAFT)).one()
    assert _review(draft.stages_json) == _review(_row(db_session).stages_json)


def test_a_blocked_ticket_moves_to_the_new_version_with_its_progress(
    isolated_db, db_session: Session, sprites: Workspace
):
    """The 226 case: blocked at visual review, its earlier stages done."""
    ticket = ticket_on(
        db_session, sprites, "226", state=TicketState.BLOCKED, stage_key=STAGE, statuses=DONE
    )
    before = instance_of(db_session, ticket).stages_json

    _migrate(isolated_db, db_session)

    instance = instance_of(db_session, ticket)
    assert instance.template_version == 4
    assert instance.stages_json == before
    assert stage_review_surface(db_session, ticket) is VisualReviewSurface.RENDERED_ASSET
    _, stages = resolve_ticket_stages(db_session, ticket)
    assert [stage.key for stage in stages][:4] == ["brief", "generate", "check", STAGE]


def test_a_done_ticket_keeps_its_pin(isolated_db, db_session: Session, sprites: Workspace):
    ticket = ticket_on(db_session, sprites, "225", state=TicketState.DONE, stage_key="done")

    _migrate(isolated_db, db_session)

    assert instance_of(db_session, ticket).template_version == 3


def test_a_ticket_whose_stage_list_differs_keeps_its_pin(
    isolated_db, db_session: Session, sprites: Workspace
):
    """Its progress is about a different stage list; moving it would misstate it."""
    ticket = ticket_on(db_session, sprites, "191", state=TicketState.BLOCKED, stage_key="generate")
    instance = instance_of(db_session, ticket)
    instance.stages_json = json.dumps(
        [{"key": "brief", "status": "done"}, {"key": "generate", "status": "blocked"}]
    )
    db_session.add(instance)

    _migrate(isolated_db, db_session)

    assert instance_of(db_session, ticket).template_version == 3


def test_a_ticket_on_an_older_version_keeps_its_pin(
    isolated_db, db_session: Session, sprites: Workspace
):
    """Versions between differ in what the operator changed; only the last one is
    this field alone."""
    ticket = ticket_on(db_session, sprites, "194", state=TicketState.BLOCKED, stage_key="brief")
    instance = instance_of(db_session, ticket)
    instance.template_version = 1
    db_session.add(instance)

    _migrate(isolated_db, db_session)

    assert instance_of(db_session, ticket).template_version == 1


def test_a_brief_a_person_rewrote_is_left_alone(
    isolated_db, db_session: Session, sprites: Workspace
):
    row = _row(db_session)
    rewritten = "Look at the sheets and say what is wrong."
    row.stages_json = json.dumps(_stages(rewritten))
    db_session.add(row)

    _migrate(isolated_db, db_session)

    review = _review(_row(db_session).stages_json)
    assert review["stage_brief"] == rewritten
    assert review["review_surface"] == VisualReviewSurface.RENDERED_ASSET


def test_a_template_without_the_stage_is_untouched(
    isolated_db, db_session: Session, sprites: Workspace
):
    row = _row(db_session)
    row.stages_json = json.dumps([s for s in _stages() if s["key"] != STAGE])
    db_session.add(row)

    _migrate(isolated_db, db_session)

    assert _row(db_session).version == 3
