"""Tests for queue management API endpoints."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from loregarden.api.queue_management import _reorder_queue_internal
from loregarden.models.domain import (
    AgentSlot,
    QueuedRun,
    QueuePosition,
    RunStatus,
    Workspace,
)
from loregarden.services.event_hub import event_hub
from loregarden.services.parallel_queue import ParallelQueueService
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select
from tests.factories import make_agent_run, make_ticket, make_workspace, queued_run


@pytest.mark.asyncio
class TestQueueReordering:
    """Test queue reordering functionality."""

    async def test_reorder_run_to_earlier_position(self, db_session: Session):
        """Test moving a run to an earlier position in queue."""
        # Create workspace
        ws = Workspace(id="ws-1", slug="ws-1", name="Test Workspace")
        db_session.add(ws)
        db_session.commit()

        # Create queued runs: run-1 pos 1, run-2 pos 2, run-3 pos 3
        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-1",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-1",
            position=2,
            status=QueuePosition.QUEUED,
        )
        run3 = queued_run(
            db_session,
            run_id="run-3",
            ticket_id="ticket-3",
            workspace_id="ws-1",
            position=3,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2, run3])
        db_session.commit()

        # Move run-3 (pos 3) to position 1
        _reorder_queue_internal(db_session, "run-3", 3, 1)

        # Verify positions: run-3 should be at 1, run-1 at 2, run-2 at 3
        updated_run3 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-3")).first()
        updated_run1 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-1")).first()
        updated_run2 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-2")).first()

        assert updated_run3.position == 1
        assert updated_run1.position == 2
        assert updated_run2.position == 3

    async def test_reorder_run_to_later_position(self, db_session: Session):
        """Test moving a run to a later position in queue."""
        ws = Workspace(id="ws-2", slug="ws-2", name="Test Workspace 2")
        db_session.add(ws)
        db_session.commit()

        # Create queued runs: run-1 pos 1, run-2 pos 2, run-3 pos 3
        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-2",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-2",
            position=2,
            status=QueuePosition.QUEUED,
        )
        run3 = queued_run(
            db_session,
            run_id="run-3",
            ticket_id="ticket-3",
            workspace_id="ws-2",
            position=3,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2, run3])
        db_session.commit()

        # Move run-1 (pos 1) to position 3
        _reorder_queue_internal(db_session, "run-1", 1, 3)

        # Verify positions: run-2 at 1, run-3 at 2, run-1 at 3
        updated_run1 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-1")).first()
        updated_run2 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-2")).first()
        updated_run3 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-3")).first()

        assert updated_run1.position == 3
        assert updated_run2.position == 1
        assert updated_run3.position == 2

    async def test_reorder_invalid_position_too_high(self, db_session: Session):
        """Test reorder with position beyond queue length."""
        from fastapi import HTTPException

        ws = Workspace(id="ws-3", slug="ws-3", name="Test Workspace 3")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-3",
            position=1,
            status=QueuePosition.QUEUED,
        )
        db_session.add(run1)
        db_session.commit()

        # Try to move to position 5 (queue length is 1)
        with pytest.raises(HTTPException) as exc_info:
            from loregarden.api.queue_management import reorder_queued_run

            reorder_queued_run("run-1", 5, db_session)

        assert exc_info.value.status_code == 400
        assert "Invalid position" in exc_info.value.detail

    async def test_reorder_invalid_position_zero(self, db_session: Session):
        """Test reorder with position 0 (should be 1-indexed)."""
        from fastapi import HTTPException

        ws = Workspace(id="ws-4", slug="ws-4", name="Test Workspace 4")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-4",
            position=1,
            status=QueuePosition.QUEUED,
        )
        db_session.add(run1)
        db_session.commit()

        with pytest.raises(HTTPException) as exc_info:
            from loregarden.api.queue_management import reorder_queued_run

            reorder_queued_run("run-1", 0, db_session)

        assert exc_info.value.status_code == 400

    async def test_reorder_non_existent_run(self, db_session: Session):
        """Test reordering a run that doesn't exist."""
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            from loregarden.api.queue_management import reorder_queued_run

            reorder_queued_run("non-existent", 1, db_session)

        assert exc_info.value.status_code == 404

    async def test_reorder_non_queued_run(self, db_session: Session):
        """Test reordering a run that's not in queue."""
        from fastapi import HTTPException

        ws = Workspace(id="ws-5", slug="ws-5", name="Test Workspace 5")
        db_session.add(ws)
        db_session.commit()

        # Create a run that has already been promoted out of the queue
        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-5",
            position=1,
            status=QueuePosition.PROMOTED,
        )
        db_session.add(run1)
        db_session.commit()

        with pytest.raises(HTTPException) as exc_info:
            from loregarden.api.queue_management import reorder_queued_run

            reorder_queued_run("run-1", 1, db_session)

        assert exc_info.value.status_code == 400
        assert "not queued" in exc_info.value.detail

    async def test_reorder_same_position(self, db_session: Session):
        """Test reordering run to its current position."""
        from loregarden.api.queue_management import reorder_queued_run

        ws = Workspace(id="ws-6", slug="ws-6", name="Test Workspace 6")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-6",
            position=1,
            status=QueuePosition.QUEUED,
        )
        db_session.add(run1)
        db_session.commit()

        result = reorder_queued_run("run-1", 1, db_session)

        assert result["status"] == "no_change"
        assert result["position"] == 1

    async def test_reorder_emits_execution_update(self, db_session: Session):
        """Verify execution_update event emitted after reorder."""
        from loregarden.api.queue_management import reorder_queued_run

        ws = Workspace(id="ws-7", slug="ws-7", name="Test Workspace 7")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-7",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-7",
            position=2,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2])
        db_session.commit()

        with patch("loregarden.api.queue_management.emit_execution_update") as mock_emit:
            result = reorder_queued_run("run-2", 1, db_session)

            assert result["status"] == "reordered"
            # The event carries nothing — one shared queue, one topic.
            # Subscribers re-read it rather than trust a payload assembled here.
            mock_emit.assert_called_once_with()

    async def test_reorder_moves_within_the_one_shared_queue(self, db_session: Session):
        """Runs from different workspaces share a single line, so a reorder
        shifts whatever sits between the two positions — including another
        workspace's run.

        This used to assert the opposite: that reordering in one workspace left
        the others untouched. There are no longer 'the others' — one slot pool
        means one queue, and a position in it is global.
        """
        ws1 = Workspace(id="ws-8", slug="ws-8", name="Workspace 1")
        ws2 = Workspace(id="ws-9", slug="ws-9", name="Workspace 2")
        db_session.add_all([ws1, ws2])
        db_session.commit()

        # Interleaved on purpose: positions 1 and 3 belong to ws-8, 2 and 4 to
        # ws-9, which is what a shared queue actually looks like.
        for position, (run_id, ws_id) in enumerate(
            [
                ("run-a-ws1", "ws-8"),
                ("run-b-ws2", "ws-9"),
                ("run-c-ws1", "ws-8"),
                ("run-d-ws2", "ws-9"),
            ],
            start=1,
        ):
            db_session.add(
                queued_run(
                    db_session,
                    run_id=run_id,
                    ticket_id=f"ticket-{position}",
                    workspace_id=ws_id,
                    position=position,
                    status=QueuePosition.QUEUED,
                )
            )
        db_session.commit()

        # Move the third run to the front.
        _reorder_queue_internal(db_session, "run-c-ws1", 3, 1)

        ordered = db_session.exec(
            select(QueuedRun)
            .where(QueuedRun.status == QueuePosition.QUEUED)
            .order_by(QueuedRun.position)
        ).all()

        assert [run.run_id for run in ordered] == [
            "run-c-ws1",
            "run-a-ws1",
            "run-b-ws2",
            "run-d-ws2",
        ]
        assert [run.position for run in ordered] == [1, 2, 3, 4]


@pytest.mark.asyncio
class TestQueueInfo:
    """Test queue information endpoint."""

    async def test_get_queue_info_with_active_runs(self, db_session: Session):
        """Get info about queue with active runs."""
        from loregarden.api.queue_management import get_queue_info

        ws = Workspace(id="ws-10", slug="ws-10", name="Test Workspace 10")
        db_session.add(ws)
        db_session.commit()

        agent_run1 = make_agent_run(
            db_session,
            run_id="run-1",
            run_code="run_1",
            ticket_id="ticket-1",
            workspace_id="ws-10",
            agent_id="dev",
        )
        agent_run2 = make_agent_run(
            db_session,
            run_id="run-2",
            run_code="run_2",
            ticket_id="ticket-2",
            workspace_id="ws-10",
            agent_id="dev",
        )
        db_session.add_all([agent_run1, agent_run2])
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-10",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-10",
            position=2,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2])
        db_session.commit()

        result = get_queue_info(db_session)

        assert result["queue_length"] == 2
        assert "active_runs_count" in result
        assert "estimated_clear_time_seconds" in result
        assert result["max_position"] == 2

    async def test_get_queue_info_empty_queue(self, db_session: Session):
        """Get info about empty queue."""
        from loregarden.api.queue_management import get_queue_info

        ws = Workspace(id="ws-11", slug="ws-11", name="Test Workspace 11")
        db_session.add(ws)
        db_session.commit()

        result = get_queue_info(db_session)

        assert result["queue_length"] == 0
        assert result["max_position"] == 0
        assert result["runs"] == []

    async def test_a_broken_queue_read_is_a_500_not_an_empty_queue(self, db_session: Session):
        """Observed during profiling: a misconfigured database path made
        `queued_runs` a missing table, and this endpoint still answered 200 with
        `queue_length: 0`. The board drew a calm, empty queue over a query that
        was failing outright."""
        from loregarden.api.queue_management import get_queue_info

        db_session.exec(text("DROP TABLE queued_runs"))

        with pytest.raises(HTTPException) as raised:
            get_queue_info(db_session)

        assert raised.value.status_code == 500

    async def test_the_readers_raise_rather_than_return_an_empty_list(self, db_session: Session):
        """`[]` is what an idle pool and an empty queue both return on success,
        so a failure that returns one cannot be told apart from either. The
        same goes for `{}` from the stats reader: `queue_status` reads
        `max_concurrent` out of it, and an empty dict rendered a calm board
        with every slot free over a query that was failing outright."""
        db_session.exec(text("DROP TABLE queued_runs"))
        db_session.exec(text("DROP TABLE agent_slots"))

        service = ParallelQueueService(db_session)

        with pytest.raises(OperationalError):
            service.get_queued_runs()
        with pytest.raises(OperationalError):
            service.get_active_runs()
        with pytest.raises(OperationalError):
            service.get_queue_stats()

    async def test_get_queue_info_estimated_clear_time(self, db_session: Session):
        """Verify estimated clear time calculation."""
        from loregarden.api.queue_management import get_queue_info

        ws = Workspace(id="ws-12", slug="ws-12", name="Test Workspace 12")
        db_session.add(ws)
        db_session.commit()

        # Create 3 queued runs (300s each = 900s)
        for i in range(1, 4):
            agent_run = make_agent_run(
                db_session,
                run_id=f"run-{i}",
                run_code=f"run_{i}",
                ticket_id=f"ticket-{i}",
                workspace_id="ws-12",
                agent_id="dev",
            )
            db_session.add(agent_run)
        db_session.commit()

        for i in range(1, 4):
            run = queued_run(
                db_session,
                run_id=f"run-{i}",
                ticket_id=f"ticket-{i}",
                workspace_id="ws-12",
                position=i,
                status=QueuePosition.QUEUED,
            )
            db_session.add(run)
        db_session.commit()

        result = get_queue_info(db_session)

        # 3 queued runs * 300s = 900s
        assert result["estimated_clear_time_seconds"] == 900


@pytest.mark.asyncio
class TestQueuePromotion:
    """Test manual queue promotion."""

    async def test_promote_run_with_available_slot(self, db_session: Session):
        """Promote queued run when slot available."""
        from loregarden.api.queue_management import promote_run

        ws = Workspace(id="ws-13", slug="ws-13", name="Test Workspace 13")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-13",
            position=1,
            status=QueuePosition.QUEUED,
        )
        db_session.add(run1)
        db_session.commit()

        with patch("loregarden.api.queue_management.ParallelQueueService") as mock_service:
            mock_instance = MagicMock()
            mock_service.return_value = mock_instance
            mock_instance.promote_from_queue = MagicMock(
                return_value={"run_id": "run-1", "slot_number": 1}
            )

            result = promote_run("run-1", db_session)

            assert result["status"] == "promoted"
            assert "slot_number" in result["message"] or "promoted_run" in result

    async def test_promote_run_no_available_slots(self, db_session: Session):
        """Try to promote when all slots occupied."""
        from loregarden.api.queue_management import promote_run

        ws = Workspace(id="ws-14", slug="ws-14", name="Test Workspace 14")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-14",
            position=1,
            status=QueuePosition.QUEUED,
        )
        db_session.add(run1)
        db_session.commit()

        with patch("loregarden.api.queue_management.ParallelQueueService") as mock_service:
            mock_instance = MagicMock()
            mock_service.return_value = mock_instance
            mock_instance.promote_from_queue = MagicMock(return_value=None)

            result = promote_run("run-1", db_session)

            assert result["status"] == "no_slots"

    async def test_promote_non_existent_run(self, db_session: Session):
        """Try to promote run that doesn't exist."""
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            from loregarden.api.queue_management import promote_run

            promote_run("non-existent", db_session)

        assert exc_info.value.status_code == 404

    async def test_promote_non_queued_run(self, db_session: Session):
        """Try to promote a run that has already left the queue."""
        from fastapi import HTTPException
        from loregarden.api.queue_management import promote_run

        ws = Workspace(id="ws-15", slug="ws-15", name="Test Workspace 15")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-15",
            position=1,
            status=QueuePosition.PROMOTED,
        )
        db_session.add(run1)
        db_session.commit()

        with pytest.raises(HTTPException) as exc_info:
            promote_run("run-1", db_session)

        assert exc_info.value.status_code == 400
        assert "not queued" in exc_info.value.detail

    async def test_promote_targets_the_requested_run_not_the_head(self, db_session: Session):
        """Promoting a run mid-queue starts that run, not the longest-waiting one.

        Regression: promote_run used to call promote_from_queue() without a
        run_id, which promotes the head of the queue. Asking to promote run-2
        would start run-1 and then report "no_slots" back to the caller.
        """
        from loregarden.api.queue_management import promote_run

        ws = Workspace(id="ws-promote-target", slug="ws-promote-target", name="Test")
        db_session.add(ws)
        db_session.commit()

        # Occupy every slot but lane 1, so this test's promote claim is the only
        # capacity left. A spare slot past the lane count would not do: the
        # pool retires an idle lane numbered beyond it before anything claims.
        # The runs first: `agent_slots.current_run_id` references agent_runs, and
        # each factory call commits — which would expire the slots mid-iteration.
        ParallelQueueService(db_session).initialize_slots()
        slots = db_session.exec(select(AgentSlot).where(AgentSlot.slot_number != 1)).all()
        busy_runs = {
            existing.slot_number: make_agent_run(
                db_session, workspace_id=ws.id, run_code=f"busy_{existing.slot_number}"
            ).id
            for existing in slots
        }
        for existing in db_session.exec(select(AgentSlot)).all():
            if existing.slot_number == 1:
                continue
            existing.is_available = False
            existing.current_run_id = busy_runs[existing.slot_number]
            db_session.add(existing)

        head = queued_run(
            db_session,
            run_id="run-head",
            ticket_id="ticket-head",
            workspace_id="ws-promote-target",
            position=1,
            status=QueuePosition.QUEUED,
        )
        target = queued_run(
            db_session,
            run_id="run-target",
            ticket_id="ticket-target",
            workspace_id="ws-promote-target",
            position=2,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([head, target])
        db_session.commit()

        # Promotion dispatches for real once its ticket resolves — which it now
        # does, since `queued_runs.ticket_id` has to name a row. Left unpatched
        # this checks a branch out in whatever repo the workspace points at.
        with patch("loregarden.services.runs.run_service.schedule_agent_run"):
            result = promote_run("run-target", db_session)

        assert result["status"] == "promoted"
        assert result["promoted_run"]["run_id"] == "run-target"

        # The requested run took a slot; the head stayed queued.
        updated_slot = db_session.exec(
            select(AgentSlot).where(AgentSlot.current_run_id == "run-target")
        ).first()
        assert updated_slot is not None
        assert updated_slot.is_available is False

        updated_head = db_session.exec(
            select(QueuedRun).where(QueuedRun.run_id == "run-head")
        ).first()
        assert updated_head.status == QueuePosition.QUEUED

        updated_target = db_session.exec(
            select(QueuedRun).where(QueuedRun.run_id == "run-target")
        ).first()
        assert updated_target.status == QueuePosition.PROMOTED

    async def test_promote_no_slots_leaves_queue_untouched(self, db_session: Session):
        """With every slot busy, promoting must not mutate the queue."""
        from loregarden.api.queue_management import promote_run

        ws = Workspace(id="ws-promote-full", slug="ws-promote-full", name="Test")
        db_session.add(ws)
        db_session.commit()

        # Occupy the lifespan-seeded pool plus an explicit busy row.
        # The runs first: `agent_slots.current_run_id` references agent_runs, and
        # each factory call commits — which would expire the slots mid-iteration.
        slots = db_session.exec(select(AgentSlot)).all()
        busy_runs = {
            existing.slot_number: make_agent_run(
                db_session, workspace_id=ws.id, run_code=f"busy_{existing.slot_number}"
            ).id
            for existing in slots
        }
        for existing in db_session.exec(select(AgentSlot)).all():
            existing.is_available = False
            existing.current_run_id = busy_runs[existing.slot_number]
            db_session.add(existing)
        slot = AgentSlot(
            workspace_id="ws-promote-full",
            slot_number=99,
            is_available=False,
            current_run_id=None,
        )
        queued = queued_run(
            db_session,
            run_id="run-waiting",
            ticket_id="ticket-waiting",
            workspace_id="ws-promote-full",
            position=1,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([slot, queued])
        db_session.commit()

        result = promote_run("run-waiting", db_session)

        assert result["status"] == "no_slots"

        unchanged = db_session.exec(
            select(QueuedRun).where(QueuedRun.run_id == "run-waiting")
        ).first()
        assert unchanged.status == QueuePosition.QUEUED
        assert unchanged.position == 1


@pytest.mark.asyncio
class TestQueueErrorHandling:
    """Test error handling in queue operations."""

    async def test_reorder_websocket_emit_failure(self, db_session: Session):
        """Handle WebSocket emit failure gracefully."""
        from loregarden.api.queue_management import reorder_queued_run

        ws = Workspace(id="ws-16", slug="ws-16", name="Test Workspace 16")
        db_session.add(ws)
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-16",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-16",
            position=2,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2])
        db_session.commit()

        # A subscriber whose event loop has gone (the dev server restarts on
        # every backend edit) must cost the notification, not the reorder.
        # Driven through the real hub: a raising mock of the emit helper would
        # only prove the mock raised.
        loop = asyncio.new_event_loop()
        loop.close()

        with (
            patch.object(event_hub, "_loop", loop),
            patch.object(event_hub, "_topics", {"workspace:ws-16": {asyncio.Queue()}}),
        ):
            result = reorder_queued_run("run-2", 1, db_session)

            assert result["status"] == "reordered"
            assert result["new_position"] == 1


@pytest.mark.asyncio
class TestQueueConcurrency:
    """Test queue operations with concurrent requests."""

    async def test_concurrent_reorder_requests(self, db_session: Session):
        """Multiple reorder requests at same time."""

        ws = Workspace(id="ws-18", slug="ws-18", name="Test Workspace 18")
        db_session.add(ws)
        db_session.commit()

        # Create queue
        for i in range(1, 4):
            run = queued_run(
                db_session,
                run_id=f"run-{i}",
                ticket_id=f"ticket-{i}",
                workspace_id="ws-18",
                position=i,
                status=QueuePosition.QUEUED,
            )
            db_session.add(run)
        db_session.commit()

        # Simulate concurrent reorders (use internal function to avoid API layer concerns)
        async def reorder_task(run_id, old_pos, new_pos):
            _reorder_queue_internal(db_session, run_id, old_pos, new_pos)

        # Execute two reorders in sequence (asyncio doesn't actually run concurrently in test context)
        await reorder_task("run-1", 1, 2)
        await reorder_task("run-3", 3, 1)

        # Verify final state is consistent
        all_runs = db_session.exec(
            select(QueuedRun).where(QueuedRun.workspace_id == "ws-18").order_by(QueuedRun.position)
        ).all()
        positions = [run.position for run in all_runs]

        # Should have consistent positions 1, 2, 3
        assert sorted(positions) == [1, 2, 3]

    async def test_reorders_from_different_workspaces_compose(self, db_session: Session):
        """Two reorders of runs owned by different workspaces still leave one
        coherent ordering, because they act on the same line."""
        ws1 = Workspace(id="ws-19", slug="ws-19", name="Workspace 1")
        ws2 = Workspace(id="ws-20", slug="ws-20", name="Workspace 2")
        db_session.add_all([ws1, ws2])
        db_session.commit()

        for position, (run_id, ws_id) in enumerate(
            [
                ("run-1-ws-19", "ws-19"),
                ("run-2-ws-19", "ws-19"),
                ("run-1-ws-20", "ws-20"),
                ("run-2-ws-20", "ws-20"),
            ],
            start=1,
        ):
            db_session.add(
                queued_run(
                    db_session,
                    run_id=run_id,
                    ticket_id=f"ticket-{position}",
                    workspace_id=ws_id,
                    position=position,
                    status=QueuePosition.QUEUED,
                )
            )
        db_session.commit()

        _reorder_queue_internal(db_session, "run-2-ws-19", 2, 1)
        _reorder_queue_internal(db_session, "run-2-ws-20", 4, 1)

        ordered = db_session.exec(
            select(QueuedRun)
            .where(QueuedRun.status == QueuePosition.QUEUED)
            .order_by(QueuedRun.position)
        ).all()

        assert ordered[0].run_id == "run-2-ws-20"
        assert ordered[1].run_id == "run-2-ws-19"
        # No duplicates and no gaps — the invariant that matters.
        assert [run.position for run in ordered] == [1, 2, 3, 4]


@pytest.mark.asyncio
class TestQueueIntegration:
    """Integration tests with other queue operations."""

    async def test_reorder_then_complete_run(self, db_session: Session):
        """Reorder, then complete a run and promote."""
        ws = Workspace(id="ws-21", slug="ws-21", name="Test Workspace 21")
        db_session.add(ws)
        db_session.commit()

        # Create queue: run-1 active, run-2 queued, run-3 queued
        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-21",
            position=None,
            status=QueuePosition.ACTIVE,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-21",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run3 = queued_run(
            db_session,
            run_id="run-3",
            ticket_id="ticket-3",
            workspace_id="ws-21",
            position=2,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2, run3])
        db_session.commit()

        # Reorder: move run-3 to position 1
        _reorder_queue_internal(db_session, "run-3", 2, 1)

        # Verify reorder worked
        updated_run3 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-3")).first()
        updated_run2 = db_session.exec(select(QueuedRun).where(QueuedRun.run_id == "run-2")).first()

        assert updated_run3.position == 1
        assert updated_run2.position == 2

    async def test_reorder_affects_queue_state(self, db_session: Session):
        """Verify reorder updates queue state for frontend."""
        from loregarden.api.queue_management import reorder_queued_run

        ws = Workspace(id="ws-22", slug="ws-22", name="Test Workspace 22")
        db_session.add(ws)
        db_session.commit()

        agent_run1 = make_agent_run(
            db_session,
            run_id="run-1",
            run_code="run_1",
            ticket_id="ticket-1",
            workspace_id="ws-22",
            agent_id="dev",
        )
        agent_run2 = make_agent_run(
            db_session,
            run_id="run-2",
            run_code="run_2",
            ticket_id="ticket-2",
            workspace_id="ws-22",
            agent_id="dev",
        )
        db_session.add_all([agent_run1, agent_run2])
        db_session.commit()

        run1 = queued_run(
            db_session,
            run_id="run-1",
            ticket_id="ticket-1",
            workspace_id="ws-22",
            position=1,
            status=QueuePosition.QUEUED,
        )
        run2 = queued_run(
            db_session,
            run_id="run-2",
            ticket_id="ticket-2",
            workspace_id="ws-22",
            position=2,
            status=QueuePosition.QUEUED,
        )
        db_session.add_all([run1, run2])
        db_session.commit()

        result = reorder_queued_run("run-2", 1, db_session)

        assert result["status"] == "reordered"

        # Assert the queue itself moved, not that a notification carried a
        # particular payload — the payload is no longer where the truth lives.
        reordered = db_session.exec(
            select(QueuedRun).where(QueuedRun.workspace_id == "ws-22").order_by(QueuedRun.position)
        ).all()
        assert [run.run_id for run in reordered] == ["run-2", "run-1"]


@pytest.mark.asyncio
class TestOnRunCompleteFailureWiring:
    """A FAILED AgentRun must mark its QueuedRun FAILED so the retry API
    (api/bulk_queue_operations.py) can see and act on it — previously
    on_run_complete never inspected run.status at all, so FAILED was never
    produced and the retry endpoints always saw an empty list."""

    def _patched_emits(self):
        return (
            patch("loregarden.services.parallel_queue.emit_run_completed"),
            patch("loregarden.services.parallel_queue.emit_execution_update"),
            patch("loregarden.services.parallel_queue.emit_queue_promoted"),
            patch("loregarden.services.parallel_queue.emit_error"),
        )

    async def test_failed_run_marks_queued_run_failed(self, db_session: Session):
        from loregarden.services.parallel_queue import ParallelQueueService

        ws = Workspace(id="ws-fail-1", slug="ws-fail-1", name="Test Workspace Fail 1")
        db_session.add(ws)
        db_session.commit()

        agent_run = make_agent_run(
            db_session,
            run_id="run-fail-1",
            run_code="run_fail_1",
            ticket_id="ticket-fail-1",
            workspace_id="ws-fail-1",
            agent_id="dev",
            status=RunStatus.FAILED,
            stderr="static_qa found 3 violations",
        )
        db_session.add(agent_run)
        db_session.commit()

        queued = queued_run(
            db_session,
            run_id="run-fail-1",
            ticket_id="ticket-fail-1",
            workspace_id="ws-fail-1",
            position=1,
            status=QueuePosition.PROMOTED,
        )
        db_session.add(queued)
        db_session.commit()

        service = ParallelQueueService(db_session)
        p1, p2, p3, p4 = self._patched_emits()
        with p1, p2, p3, p4:
            service.on_run_complete("run-fail-1")

        db_session.refresh(queued)
        assert queued.status == QueuePosition.FAILED
        assert "static_qa" in queued.failure_reason
        assert queued.last_failed_at is not None

    async def test_failed_run_visible_via_get_failed_entries(self, db_session: Session):
        from loregarden.api.bulk_queue_operations import get_failed_entries
        from loregarden.services.parallel_queue import ParallelQueueService

        ws = Workspace(id="ws-fail-2", slug="ws-fail-2", name="Test Workspace Fail 2")
        db_session.add(ws)
        db_session.commit()

        agent_run = make_agent_run(
            db_session,
            run_id="run-fail-2",
            run_code="run_fail_2",
            ticket_id="ticket-fail-2",
            workspace_id="ws-fail-2",
            agent_id="dev",
            status=RunStatus.FAILED,
            stderr="agent crashed",
        )
        db_session.add(agent_run)
        db_session.commit()

        queued = queued_run(
            db_session,
            run_id="run-fail-2",
            ticket_id="ticket-fail-2",
            workspace_id="ws-fail-2",
            position=1,
            status=QueuePosition.PROMOTED,
        )
        db_session.add(queued)
        db_session.commit()

        service = ParallelQueueService(db_session)
        p1, p2, p3, p4 = self._patched_emits()
        with p1, p2, p3, p4:
            service.on_run_complete("run-fail-2")

        failed = get_failed_entries("ws-fail-2", db_session)
        assert len(failed) == 1
        # `entry_id` is the address now; `run_id` rides along for display and is
        # null on every lane entry, which is why it could never be the key.
        assert failed[0]["entry_id"] == queued.id
        assert failed[0]["run_id"] == "run-fail-2"
        assert failed[0]["failure_reason"] == "agent crashed"

    async def test_successful_run_does_not_mark_queued_run_failed(self, db_session: Session):
        from loregarden.services.parallel_queue import ParallelQueueService

        ws = Workspace(id="ws-ok-1", slug="ws-ok-1", name="Test Workspace OK 1")
        db_session.add(ws)
        db_session.commit()

        agent_run = make_agent_run(
            db_session,
            run_id="run-ok-1",
            run_code="run_ok_1",
            ticket_id="ticket-ok-1",
            workspace_id="ws-ok-1",
            agent_id="dev",
            status=RunStatus.SUCCEEDED,
        )
        db_session.add(agent_run)
        db_session.commit()

        queued = queued_run(
            db_session,
            run_id="run-ok-1",
            ticket_id="ticket-ok-1",
            workspace_id="ws-ok-1",
            position=1,
            status=QueuePosition.PROMOTED,
        )
        db_session.add(queued)
        db_session.commit()

        service = ParallelQueueService(db_session)
        p1, p2, p3, p4 = self._patched_emits()
        with p1, p2, p3, p4:
            service.on_run_complete("run-ok-1")

        db_session.refresh(queued)
        assert queued.status == QueuePosition.PROMOTED
        assert queued.failure_reason == ""


@pytest.mark.asyncio
class TestQueuedOrchestrationIdentity:
    """A queued orchestration is addressed by its entry id, because it has no run.

    `QueuedRun.run_id` is null until a lane reaches an orchestration entry, and
    the board's Promote sends the row's `run_id` — "" for every such entry — so
    both the endpoint and the service looked up by a value no queued
    orchestration carries, and every Promote and reorder on one answered 404
    (lg-carry-product-3508).
    """

    @staticmethod
    def _orchestration_entry(
        session: Session, *, workspace_id: str, ticket_id: str, position: int
    ) -> QueuedRun:
        make_workspace(session, workspace_id=workspace_id, slug=workspace_id)
        make_ticket(session, workspace_id=workspace_id, ticket_id=ticket_id)
        entry = QueuedRun(
            run_id=None,
            ticket_id=ticket_id,
            workspace_id=workspace_id,
            position=position,
            status=QueuePosition.QUEUED,
        )
        session.add(entry)
        session.commit()
        return entry

    async def test_reorder_reaches_an_entry_with_no_run(self, db_session: Session):
        from loregarden.api.queue_management import reorder_queued_run

        head = self._orchestration_entry(
            db_session, workspace_id="ws-entry-id", ticket_id="ticket-entry-head", position=1
        )
        target = self._orchestration_entry(
            db_session, workspace_id="ws-entry-id", ticket_id="ticket-entry-target", position=2
        )

        result = reorder_queued_run(target.id, 1, db_session)

        assert result["status"] == "reordered"
        db_session.refresh(target)
        db_session.refresh(head)
        assert target.position == 1
        assert head.position == 2

    async def test_promote_puts_a_lane_entry_at_the_front_of_its_lane(self, db_session: Session):
        """A lane entry cannot take a slot, so Promote means first in its lane.

        `owned_by_shared_queue` refuses to promote an entry with no run — a slot
        claimed for `run_id=None` dispatches nothing and strands the lane — and
        `QueueLaneService.start_lane_head` starts whatever is at the lane's
        front. Asking to promote one used to 404; now it reorders.
        """
        from loregarden.api.queue_management import promote_run

        head = self._orchestration_entry(
            db_session,
            workspace_id="ws-entry-promote",
            ticket_id="ticket-promote-head",
            position=1,
        )
        middle = self._orchestration_entry(
            db_session,
            workspace_id="ws-entry-promote",
            ticket_id="ticket-promote-middle",
            position=2,
        )
        target = self._orchestration_entry(
            db_session,
            workspace_id="ws-entry-promote",
            ticket_id="ticket-promote-target",
            position=3,
        )

        result = promote_run(target.id, db_session)

        assert result["status"] == "moved_to_front"
        for entry in (head, middle, target):
            db_session.refresh(entry)
        assert target.position == 1
        # The rest keep their order behind it, and none of them started.
        assert [head.position, middle.position] == [2, 3]
        assert {entry.status for entry in (head, middle, target)} == {QueuePosition.QUEUED}

    async def test_an_unknown_id_is_still_a_404(self, db_session: Session):
        from loregarden.api.queue_management import promote_run

        with pytest.raises(HTTPException) as exc_info:
            promote_run("", db_session)

        assert exc_info.value.status_code == 404
