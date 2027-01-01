"""`stage_state`: the stage-status table, its one writer, and the scan that keeps it the one."""

from __future__ import annotations

import ast
import json
from itertools import product
from pathlib import Path

_AUGMENTED_ASSIGN_NODES = (ast.AugAssign, ast.AnnAssign)

import pytest
from loregarden.models.domain import StageStatus, Ticket, WorkflowInstance
from loregarden.services import stage_state
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.stage_state import (
    STAGE_TRANSITIONS,
    IllegalStageTransition,
    can_transition,
    rewrite_stages,
)
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from loregarden.testing.factories import make_task_in_tree
from sqlmodel import Session

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
OWNER = PACKAGE / "services" / "stage_state.py"

EDGES = list(product(StageStatus, StageStatus))


def test_the_table_covers_every_status():
    assert set(STAGE_TRANSITIONS) == set(StageStatus)


def test_a_skipped_stage_leaves_only_by_being_reopened_or_blocked_by_a_late_run():
    assert STAGE_TRANSITIONS[StageStatus.WONT_DO] == {StageStatus.PENDING, StageStatus.BLOCKED}


def test_every_other_status_may_reach_every_other():
    """Production makes all of these but BLOCKED -> AWAITING (24 of 25 seen)."""
    for current in set(StageStatus) - {StageStatus.WONT_DO}:
        assert STAGE_TRANSITIONS[current] == set(StageStatus) - {current}


def test_a_same_status_write_is_not_an_edge():
    assert all(can_transition(status, status) for status in StageStatus)


# ---- every edge through the writer, on a real row ----------------------------


@pytest.fixture
def workflow(db_session: Session) -> tuple[Ticket, WorkflowInstance, list]:
    ticket = make_task_in_tree(db_session, "stage state")
    _, stages = resolve_ticket_stages(db_session, ticket)
    instance = OrchestrationService(db_session).get_workflow_instance(ticket.id)
    assert instance is not None
    return ticket, instance, stages


def _put(session: Session, instance: WorkflowInstance, key: str, status: StageStatus) -> None:
    """Seed a stage's status as test setup (tests are not scanned)."""
    rows = json.loads(instance.stages_json)
    for row in rows:
        if row["key"] == key:
            row["status"] = status.value
    instance.stages_json = json.dumps(rows)
    session.add(instance)
    session.commit()


def _with(instance: WorkflowInstance, key: str, status: StageStatus) -> str:
    rows = json.loads(instance.stages_json)
    for row in rows:
        if row["key"] == key:
            row["status"] = status.value
    return json.dumps(rows)


@pytest.mark.parametrize(("current", "target"), EDGES, ids=lambda s: s.value)
def test_every_edge_is_written_or_refused_whole(db_session, workflow, current, target):
    _, instance, stages = workflow
    key = stages[1].key
    _put(db_session, instance, key, current)
    before = instance.stages_json

    if can_transition(current, target):
        rewrite_stages(instance, _with(instance, key, target), caller="test")
        db_session.add(instance)
        db_session.commit()
        db_session.refresh(instance)
        assert parse_stage_map(instance, stages)[key] is target
        return

    with pytest.raises(IllegalStageTransition) as refused:
        rewrite_stages(instance, _with(instance, key, target), caller="test")
    assert instance.stages_json == before
    message = str(refused.value)
    assert f"stage '{key}': {current.value} -> {target.value}" in message
    assert "refused for test" in message
    assert f"ticket {instance.ticket_id}" in message
    assert "legal from wont_do: blocked, pending" in message


def test_one_illegal_stage_refuses_the_whole_rewrite(db_session, workflow):
    _, instance, stages = workflow
    first, second = stages[0].key, stages[1].key
    _put(db_session, instance, second, StageStatus.WONT_DO)
    rows = json.loads(_with(instance, first, StageStatus.DONE))
    for row in rows:
        if row["key"] == second:
            row["status"] = StageStatus.DONE.value
    before = instance.stages_json

    with pytest.raises(IllegalStageTransition):
        rewrite_stages(instance, json.dumps(rows), caller="test")

    assert instance.stages_json == before


def test_a_stage_new_to_the_map_is_not_an_edge(db_session, workflow):
    """A template switch adds stages the old map never had."""
    _, instance, _ = workflow
    rows = json.loads(instance.stages_json) + [{"key": "brand-new", "status": "done"}]
    rewrite_stages(instance, json.dumps(rows), caller="test")
    assert json.loads(instance.stages_json)[-1] == {"key": "brand-new", "status": "done"}


def test_set_stage_status_is_checked_and_names_who_called_it(db_session, workflow):
    ticket, instance, stages = workflow
    key = stages[1].key
    _put(db_session, instance, key, StageStatus.WONT_DO)

    with pytest.raises(IllegalStageTransition) as refused:
        set_stage_status(ticket, instance, stages, key, StageStatus.DONE)

    assert "set_stage_status <- test_set_stage_status_is_checked" in refused.value.caller
    assert parse_stage_map(instance, stages)[key] is StageStatus.WONT_DO


def test_set_stage_status_reopens_a_skipped_stage(db_session, workflow):
    ticket, instance, stages = workflow
    key = stages[1].key
    _put(db_session, instance, key, StageStatus.WONT_DO)

    set_stage_status(ticket, instance, stages, key, StageStatus.PENDING)

    assert parse_stage_map(instance, stages)[key] is StageStatus.PENDING


# ---- the scan: nothing else assigns stages_json --------------------------------

#: `WorkflowTemplate.stages_json` holds a template's stage definitions, not an
#: instance's statuses. Only Studio writes it, under these names.
TEMPLATE_WRITES = {
    ("services/studio_service.py", "workflow"),
    ("services/studio_service.py", "template"),
}


def _target_name(node: ast.expr) -> str:
    return node.value.id if isinstance(node.value, ast.Name) else ast.unparse(node.value)


def stages_json_offences(source: str, relative: str = "") -> list[tuple[int, str]]:
    """Every line in ``source`` that assigns an instance's `stages_json` directly."""
    if "stages_json" not in source:
        return []  # every offence names the attribute; parsing the rest cost seconds
    found = []
    for node in ast.walk(ast.parse(source)):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, _AUGMENTED_ASSIGN_NODES):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr == "stages_json":
                if (relative, _target_name(target)) not in TEMPLATE_WRITES:
                    found.append((node.lineno, ast.unparse(node)[:80]))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "stages_json"
        ):
            found.append((node.lineno, ast.unparse(node)[:80]))
    return found


def _scanned_files() -> list[Path]:
    # Migrations rewrite stored rows before the table means anything; `testing/`
    # seeds rows already in the state a scenario needs. Neither moves a stage.
    return [
        path
        for path in PACKAGE.rglob("*.py")
        if path != OWNER
        and "testing" not in path.relative_to(PACKAGE).parts[:1]
        and not ("db" in path.parts and ("versions" in path.parts or "migration" in path.name))
    ]


def test_no_module_writes_stages_json_directly():
    """The property that makes the table worth anything."""
    offenders = [
        f"{path.relative_to(PACKAGE)}:{line}: {offence}"
        for path in _scanned_files()
        for line, offence in stages_json_offences(
            path.read_text(encoding="utf-8"), path.relative_to(PACKAGE).as_posix()
        )
    ]
    assert offenders == [], (
        "move a workflow instance's stages_json through stage_state.rewrite_stages "
        "(or workflow_state.set_stage_status for one stage), so every edge is "
        "checked against STAGE_TRANSITIONS"
    )


#: Every module that assigned `stages_json` before it was routed here.
ROUTED_WRITERS = {
    "db/closed_workflow_guard.py",
    "services/stages/stage_fanout_service.py",
    "services/tickets/ticket_manual_edit.py",
    "services/workflow_routing.py",
    "services/workflow_service.py",
    "services/workflow_state.py",
}


def test_each_routed_writer_still_goes_through_the_owner():
    missing = [
        rel
        for rel in sorted(ROUTED_WRITERS)
        if "stage_state.rewrite_stages(" not in (PACKAGE / rel).read_text(encoding="utf-8")
    ]
    assert missing == []


def test_the_scan_flags_a_direct_write():
    source = (
        "def f(instance):\n"
        "    instance.stages_json = '[]'\n"
        "    setattr(instance, 'stages_json', '[]')\n"
        "    instance.stages_json += ''\n"
    )
    assert sorted(line for line, _ in stages_json_offences(source)) == [2, 3, 4]


def test_the_scan_leaves_template_writes_and_reads_alone():
    source = (
        "def f(workflow, instance):\n"
        "    workflow.stages_json = '[]'\n"
        "    x = instance.stages_json\n"
        "    stage_state.rewrite_stages(instance, x, caller='f')\n"
    )
    assert stages_json_offences(source, "services/studio_service.py") == []
    assert [line for line, _ in stages_json_offences(source, "services/other.py")] == [2]


def test_the_owner_is_the_only_unscanned_writer():
    assert OWNER.exists()
    assert "instance.stages_json = stages_json" in OWNER.read_text(encoding="utf-8")
    assert stage_state.rewrite_stages.__module__ == "loregarden.services.stage_state"
