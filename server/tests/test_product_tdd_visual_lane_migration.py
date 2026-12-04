"""tinkercg and loremaker move onto `product-tdd` v2; in-flight tickets do not move.

AC4 of lg-carry-product-885. The property worth the test is the NEGATIVE one: an
instance that has a run keeps its previous template pin and its
`workflow_stage_key` byte-for-byte. `WorkflowService.set_workspace_template`
gives every ticket on the old template a fresh all-pending stage list, started or
not, so a migration written with it passes "both workspaces point at product-tdd"
and silently rewinds work in flight.
"""

from __future__ import annotations

import inspect
import json

import pytest
from loregarden.db.versions import product_tdd_visual_lane as lane_migration
from loregarden.db.versions.product_tdd_template import STAGES as V1_STAGES
from loregarden.models.domain import (
    TicketState,
    WorkflowTemplate,
    WorkflowTemplateVersion,
    Workspace,
)
from sqlalchemy import text
from sqlmodel import Session, select
from tests.factories import make_agent_run
from tests.template_move_helpers import (
    bound_workspace,
    instance_of,
    template,
    ticket_on,
)

PRODUCT = "product-tdd"
OLD = "loregarden-tdd"
#: The version `product-tdd` is published at once the visual lane is in it.
NEW_VERSION = 2


@pytest.fixture(autouse=True)
def _rewind_product_tdd_to_v1(db_session: Session) -> None:
    """Put `product-tdd` back to the row this migration runs against.

    The seeded test database has applied every migration, this one included, so
    without the rewind the body under test is a guarded no-op and every
    assertion below would be asserting the fixture.
    """
    row = db_session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == PRODUCT)).one()
    for snapshot in db_session.exec(
        select(WorkflowTemplateVersion).where(
            WorkflowTemplateVersion.template_id == row.id,
            WorkflowTemplateVersion.version > 1,
        )
    ).all():
        db_session.delete(snapshot)
    row.version = 1
    row.stages_json = json.dumps(V1_STAGES)
    db_session.add(row)
    db_session.commit()


def _migrate(isolated_db, session: Session) -> None:
    session.commit()
    with isolated_db.begin() as conn:
        lane_migration.m_product_tdd_visual_lane(conn)
    session.expire_all()


@pytest.fixture(name="tinkercg")
def tinkercg_fixture(db_session: Session) -> Workspace:
    """tinkercg was still on the generic template; AC4's open half."""
    return bound_workspace(db_session, "tinkercg", OLD)


@pytest.fixture(name="loremaker")
def loremaker_fixture(db_session: Session) -> Workspace:
    """loremaker was already on product-tdd, pinned at a version with no lane."""
    return bound_workspace(db_session, "loremaker", PRODUCT)


# ---- both workspaces run on it -------------------------------------------------------


def test_both_workspace_rows_point_at_product_tdd(
    isolated_db, db_session: Session, tinkercg: Workspace, loremaker: Workspace
):
    _migrate(isolated_db, db_session)

    product = template(db_session, PRODUCT)
    assert tinkercg.workflow_template_id == product.id
    assert loremaker.workflow_template_id == product.id


def test_the_template_is_republished_at_the_new_version_with_a_snapshot(
    isolated_db, db_session: Session, tinkercg: Workspace
):
    _migrate(isolated_db, db_session)

    product = template(db_session, PRODUCT)
    assert product.version == NEW_VERSION
    snapshots = {
        snapshot.version: snapshot
        for snapshot in db_session.exec(
            select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == product.id)
        ).all()
    }
    assert NEW_VERSION in snapshots, sorted(snapshots)
    assert 1 in snapshots, "the outgoing version must be snapshot-able for pinned work"
    stored = json.loads(json.loads(snapshots[NEW_VERSION].snapshot_json)["stages_json"])
    review = next(stage for stage in stored if stage["key"] == "review")
    assert {"agent_id": "visual_qa"} in review["parallel_agents"]


def test_running_it_twice_changes_nothing_more(
    isolated_db, db_session: Session, tinkercg: Workspace, loremaker: Workspace
):
    """The suite applies every migration twice; a second bump to v3 is a defect."""
    _migrate(isolated_db, db_session)
    after_once = template(db_session, PRODUCT).stages_json

    _migrate(isolated_db, db_session)

    product = template(db_session, PRODUCT)
    assert (product.version, product.stages_json) == (NEW_VERSION, after_once)


# ---- never-run backlog moves ---------------------------------------------------------


@pytest.mark.parametrize("workspace_name", ["tinkercg", "loremaker"])
def test_a_never_run_backlog_instance_is_pinned_at_the_new_version(
    isolated_db, db_session: Session, request, workspace_name: str
):
    workspace = request.getfixturevalue(workspace_name)
    ticket = ticket_on(
        db_session, workspace, "backlog", state=TicketState.BACKLOG, stage_key="plan"
    )

    _migrate(isolated_db, db_session)

    instance = instance_of(db_session, ticket)
    assert instance.template_id == template(db_session, PRODUCT).id
    assert instance.template_version == NEW_VERSION


def test_no_instance_is_left_following_the_live_template_unpinned(
    isolated_db, db_session: Session, tinkercg: Workspace, loremaker: Workspace
):
    """`pin_unpinned`'s half of AC4.

    An unpinned instance follows whatever the template says now, so an edit
    moves work nobody asked to move. Kills the mutant that bumps the version
    and moves the backlog but never pins what was already there.
    """
    started = ticket_on(
        db_session,
        loremaker,
        "started-unpinned",
        state=TicketState.IN_PROGRESS,
        stage_key="implement",
        statuses={"triage": "done", "plan": "done"},
        pinned=False,
    )
    make_agent_run(
        db_session,
        workspace_id=loremaker.id,
        ticket_id=started.id,
        run_id="run-unpinned",
    )

    _migrate(isolated_db, db_session)

    assert instance_of(db_session, started).template_version == 1


# ---- in-flight tickets stay exactly where they are -----------------------------------


def test_a_started_tinkercg_instance_keeps_its_pin_and_stage_key_byte_for_byte(
    isolated_db, db_session: Session, tinkercg: Workspace
):
    """AC4's named test. The stage list is compared as the stored STRING.

    `set_workspace_template` would leave `workflow_stage_key` plausible while
    rewriting every stage status to pending, so comparing only the key passes
    the destructive implementation.
    """
    ticket = ticket_on(
        db_session,
        tinkercg,
        "in-flight",
        state=TicketState.IN_PROGRESS,
        stage_key="testing",
        statuses={"plan": "done", "context": "done"},
    )
    before = instance_of(db_session, ticket)
    expected = (
        before.template_id,
        before.template_version,
        before.current_stage_key,
        before.stages_json,
    )
    expected_key = ticket.workflow_stage_key

    _migrate(isolated_db, db_session)

    after = instance_of(db_session, ticket)
    assert (
        after.template_id,
        after.template_version,
        after.current_stage_key,
        after.stages_json,
    ) == expected
    assert after.template_id == template(db_session, OLD).id
    assert ticket.workflow_stage_key == expected_key


@pytest.mark.parametrize(
    "state", [TicketState.IN_PROGRESS, TicketState.BLOCKED, TicketState.BACKLOG]
)
def test_an_instance_with_a_run_never_moves_whatever_its_state(
    isolated_db, db_session: Session, tinkercg: Workspace, state: TicketState
):
    """ "Never run" is the predicate, not "not in progress"."""
    ticket = ticket_on(db_session, tinkercg, f"ran-{state.value}", state=state, stage_key="context")
    make_agent_run(
        db_session,
        workspace_id=tinkercg.id,
        ticket_id=ticket.id,
        run_id=f"run-{state.value}",
    )
    before = instance_of(db_session, ticket).stages_json

    _migrate(isolated_db, db_session)

    after = instance_of(db_session, ticket)
    assert after.template_id == template(db_session, OLD).id
    assert after.stages_json == before


def test_another_workspace_on_the_generic_template_is_not_dragged_along(
    isolated_db, db_session: Session, tinkercg: Workspace
):
    """AC4 names tinkercg and loremaker. lore-eden shares `loregarden-tdd`."""
    lore_eden = bound_workspace(db_session, "lore-eden", OLD)
    ticket = ticket_on(
        db_session, lore_eden, "backlog", state=TicketState.BACKLOG, stage_key="context"
    )

    _migrate(isolated_db, db_session)

    assert lore_eden.workflow_template_id == template(db_session, OLD).id
    assert instance_of(db_session, ticket).template_id == template(db_session, OLD).id


def test_the_generic_template_itself_is_untouched(
    isolated_db, db_session: Session, tinkercg: Workspace
):
    old = template(db_session, OLD)
    before = (old.version, old.stages_json, old.transitions_json)

    _migrate(isolated_db, db_session)

    old = template(db_session, OLD)
    assert (old.version, old.stages_json, old.transitions_json) == before


# ---- the forbidden implementation ----------------------------------------------------


def test_the_migration_does_not_reach_for_set_workspace_template():
    """AC4 forbids it by name. A source assertion, because the behavioural tests
    above only catch it on a ticket shape this suite happens to build."""
    source = inspect.getsource(lane_migration)

    assert "set_workspace_template" not in source


def test_the_migration_uses_the_move_helpers_ac4_names():
    source = inspect.getsource(lane_migration)

    for helper in ("move_never_run_backlog", "pin_unpinned", "snapshot_template_version"):
        assert helper in source, helper


def test_a_database_with_neither_workspace_still_gets_the_new_version(
    isolated_db, db_session: Session
):
    """A fresh checkout, and the CI database, have no product workspace rows."""
    with isolated_db.begin() as conn:
        conn.execute(text("UPDATE workspaces SET workflow_template_id=NULL"))

    _migrate(isolated_db, db_session)

    assert template(db_session, PRODUCT).version == NEW_VERSION
