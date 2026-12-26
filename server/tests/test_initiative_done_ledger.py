"""An initiative is finished only when its work is on main, not when its states read done."""

from __future__ import annotations

import pytest
from loregarden.agents.initiative_drive_prompt import initiative_drive_blocks
from loregarden.models.domain import Ticket, TicketState, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.initiative_schemas import DoneLedgerView, LedgerItem
from loregarden.models.domain.plan_enums import NodeStatus
from loregarden.models.domain.work_item_types import WorkItemType
from loregarden.services.initiative_done_ledger import NAMED, done_ledger, ledger_lines
from loregarden.services.initiative_graph import build_plan
from loregarden.services.initiative_plan_service import plan_view
from loregarden.testing.factories import make_ticket
from sqlmodel import Session, select


@pytest.fixture
def workspace(db_session: Session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture
def initiative(db_session: Session) -> Ticket:
    return make_ticket(
        db_session,
        workspace_id=None,
        external_id="init-1",
        title="Ship it",
        work_item_type=WorkItemType.INITIATIVE,
    )


@pytest.fixture
def milestone(db_session: Session, workspace: Workspace, initiative: Ticket) -> Ticket:
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="ms-1",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )


def _leaf(
    session: Session,
    workspace: Workspace,
    parent: Ticket,
    external_id: str,
    state: TicketState,
    *,
    landed: str = "",
    on_base: str = "",
) -> Ticket:
    ticket = make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        state=state,
        parent_ticket_id=parent.id,
    )
    ticket.landed_sha = landed
    ticket.on_base_sha = on_base
    session.add(ticket)
    session.commit()
    return ticket


def _ledger(session: Session, initiative: Ticket) -> DoneLedgerView:
    return done_ledger(session, build_plan(session, initiative, now=utcnow()))


def _ids(items: list[LedgerItem]) -> list[str]:
    return [i.external_id for i in items]


def test_each_leaf_lands_in_the_one_bucket_its_delivery_earns(
    db_session: Session, workspace: Workspace, initiative: Ticket, milestone: Ticket
):
    _leaf(db_session, workspace, milestone, "t-main", TicketState.DONE, landed="a", on_base="b")
    _leaf(db_session, workspace, milestone, "t-landed", TicketState.DONE, landed="a")
    _leaf(db_session, workspace, milestone, "t-rollup", TicketState.DONE)
    _leaf(db_session, workspace, milestone, "t-dropped", TicketState.WONT_DO)
    _leaf(db_session, workspace, milestone, "t-open", TicketState.BACKLOG)

    ledger = _ledger(db_session, initiative)

    assert _ids(ledger.on_base) == ["t-main"]
    assert _ids(ledger.landed_not_on_base) == ["t-landed"]
    assert _ids(ledger.done_not_landed) == ["t-rollup"]
    assert _ids(ledger.dropped) == ["t-dropped"]
    assert [i for items in ledger.open_by_status.values() for i in _ids(items)] == ["t-open"]
    # The milestone is a parent: its children are what it delivers, so it is not counted.
    assert ledger.total == 5
    assert not ledger.finished


def test_done_states_without_a_landing_are_not_finished(
    db_session: Session, workspace: Workspace, initiative: Ticket, milestone: Ticket
):
    """The init-pre-tinkercg-3 case: every state reads done, the work never reached main."""
    _leaf(db_session, workspace, milestone, "t-1", TicketState.DONE, landed="a", on_base="b")
    _leaf(db_session, workspace, milestone, "t-2", TicketState.DONE)

    ledger = _ledger(db_session, initiative)

    assert not ledger.finished
    assert "NOT finished." in ledger_lines(ledger)[0]
    assert "- done, no landing recorded (1): t-2" in ledger_lines(ledger)


def test_on_main_and_wont_do_together_are_finished(
    db_session: Session, workspace: Workspace, initiative: Ticket, milestone: Ticket
):
    _leaf(db_session, workspace, milestone, "t-1", TicketState.DONE, landed="a", on_base="b")
    _leaf(db_session, workspace, milestone, "t-2", TicketState.WONT_DO)

    ledger = _ledger(db_session, initiative)

    assert ledger.finished
    assert ledger_lines(ledger) == [
        "Done ledger: 2 of 2 work items settled on main (1 on main, 1 won't-do). FINISHED."
    ]


def test_a_plan_whose_every_leaf_was_waived_is_finished(
    db_session: Session, workspace: Workspace, initiative: Ticket, milestone: Ticket
):
    """lg-carry-product-3275 AC10, and the boundary the test above does not reach:
    with no `on_base` leaf to carry it, `finished` rests on `dropped` being
    counted as settled and never consulted by the predicate itself. This is
    regression cover only — `finished` already never reads `dropped`, so the
    ledger half of that ticket needs no edit; what blocked FINISHED was a waived
    leaf reading `done`, which lands in `done_not_landed` and is the derivation.
    """
    _leaf(db_session, workspace, milestone, "t-1", TicketState.WONT_DO)
    _leaf(db_session, workspace, milestone, "t-2", TicketState.WONT_DO)

    ledger = _ledger(db_session, initiative)

    assert _ids(ledger.dropped) == ["t-1", "t-2"]
    assert (ledger.done_not_landed, ledger.landed_not_on_base, ledger.open_count) == ([], [], 0)
    assert ledger.finished
    assert "FINISHED." in ledger_lines(ledger)[0]


def test_a_waived_leaf_reading_done_is_what_blocks_finished(
    db_session: Session, workspace: Workspace, initiative: Ticket, milestone: Ticket
):
    """The defect's shape in the ledger: the leaf was waived, its state derived
    back to `done`, and with no landing it buckets as `done_not_landed` — which
    `finished` does consult. The fix is the derivation, not the bucketing."""
    _leaf(db_session, workspace, milestone, "t-1", TicketState.DONE, landed="a", on_base="b")
    _leaf(db_session, workspace, milestone, "t-waived", TicketState.DONE)

    ledger = _ledger(db_session, initiative)

    assert _ids(ledger.done_not_landed) == ["t-waived"]
    assert not ledger.finished


def test_an_empty_plan_is_not_finished(db_session: Session, initiative: Ticket):
    ledger = _ledger(db_session, initiative)

    assert not ledger.finished
    assert "no work items yet" in ledger_lines(ledger)[0]


def test_a_long_bucket_names_the_first_few_and_counts_the_rest():
    items = [LedgerItem(id=str(i), external_id=f"t-{i:02}", title="") for i in range(12)]
    lines = ledger_lines(
        DoneLedgerView(open_by_status={NodeStatus.READY: items}, total=12, open_count=12)
    )

    assert lines[1].startswith("- open, ready (12): t-00, ")
    assert lines[1].endswith(f"and {12 - NAMED} more")


def test_blocked_work_is_listed_before_ready_and_waiting():
    def one(name: str) -> list[LedgerItem]:
        return [LedgerItem(id=name, external_id=name, title="")]

    lines = ledger_lines(
        DoneLedgerView(
            open_by_status={
                NodeStatus.WAITING: one("w"),
                NodeStatus.READY: one("r"),
                NodeStatus.BLOCKED: one("b"),
            },
            total=3,
            open_count=3,
        )
    )

    assert [line.split(" (")[0] for line in lines[1:]] == [
        "- open, blocked",
        "- open, ready",
        "- open, waiting",
    ]


def test_the_drive_carries_the_ledger_and_forbids_asking_for_allowed_moves():
    blocks = initiative_drive_blocks("Ship it", ["Done ledger: 0 of 1 … NOT finished."])
    text = "\n".join(blocks)

    assert "### Your job on this thread: finish Ship it" in text
    assert "Done ledger: 0 of 1 … NOT finished." in text
    assert "Never end a turn on 'want me to…?'" in text
    assert "loregarden_register_chat_wait" in text
    assert "run the exact tests CI named" in text
    assert "LOREGARDEN_FULL_TESTS" not in text, "a push that asks for the full suite is refused"
    assert "loregarden_land_ticket on the tree's root" in text
    assert "force-push" in text.split("Ask first:")[1]


def test_the_drive_never_raises_the_cap_without_asking():
    """The operator set 1 on init-tinkercg-build-1 and two threads raised it to 4."""
    text = "\n".join(initiative_drive_blocks("Ship it", ["Done ledger: 0 of 1 … NOT finished."]))
    allowed, asked = text.split("Ask first:")

    assert "raise its max_parallel" not in allowed
    assert "raise max_parallel" not in text.replace("never raise max_parallel", "")
    assert "max_parallel above 1" in asked
    assert "max_parallel 1 when you do" in allowed


def test_the_drive_leaves_an_autopilot_the_operator_turned_off_off():
    """init-tinkercg-build-1, 2026-12-15: told to turn on any autopilot that was off,
    a thread undid the operator's off and its 12h timer three times in a day."""
    text = "\n".join(initiative_drive_blocks("Ship it", ["Done ledger: 0 of 1 … NOT finished."]))
    allowed, asked = text.split("Ask first:")

    assert "the autopilot off," not in allowed
    assert (
        "If the operator turned it off, or its timer or schedule stopped it, leave it off"
        in allowed
    )
    assert "turning the autopilot back on after the operator turned it off" in asked


def test_the_plan_view_carries_the_ledger(
    db_session: Session, workspace: Workspace, initiative: Ticket, milestone: Ticket
):
    """The page, the plan tool and the chat prompt all read this one computation."""
    _leaf(db_session, workspace, milestone, "t-1", TicketState.DONE, landed="a")

    view = plan_view(db_session, initiative.id)

    assert [i.external_id for i in view.done_ledger.landed_not_on_base] == ["t-1"]
    assert view.done_ledger.total == 1
    assert view.model_dump(mode="json")["done_ledger"]["finished"] is False
