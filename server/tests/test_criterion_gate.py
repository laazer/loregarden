"""A ticket enters its gate only with every acceptance criterion answered for.

The check reruns the tests each criterion names, at HEAD, in a real checkout:
a throwaway git repo with real test files, run by a real command. A test that
was not rerun is never reported as one that was.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    BlockKind,
    CriterionDisposition,
    DockerLease,
    DomainEvent,
    EventType,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services import criterion_split_creator  # noqa: F401 — installs the creator
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.auto_decisions import auto_decisions_under
from loregarden.services.capacity.capacity_errors import CAPACITY_UNAVAILABLE_PREFIX
from loregarden.services.criterion_gate import check_criteria_if_due
from loregarden.services.criterion_gate_stages import check_due, gate_of
from loregarden.services.criterion_ledger import (
    record_delegation,
    settle_met,
    settlements_of,
)
from loregarden.services.gates.gate_capacity import GateCapacityUnavailable, GateLease
from loregarden.services.named_tests import _render, _runner_for
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_profile import (
    CriterionTestCommand,
    GatesConfig,
    OrchestrationProfile,
    load_profile_from_path,
    orchestration_dir,
)
from loregarden.services.rework_feedback import latest_rework_context
from loregarden.services.scope_invariants import DONE_TICKETS_HAVE_SETTLED_CRITERIA
from loregarden.services.seed import seed_database
from loregarden.services.unsettled_criteria_runs import done_tickets_with_unsettled_criteria
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import (
    next_executable_stage,
    parse_stage_map,
    set_stage_status,
)
from sqlmodel import Session, select
from tests.factories import make_agent_run, make_workspace_ticket

CRITERIA = ["Width is read on every arm", "Errors name the arm"]

#: The live V3 template's spine: a verify stage, then review, then the gate.
V3_SHAPE = [
    {"key": "spec", "name": "Spec", "agent_id": "spec", "order": 1},
    {"key": "implement", "name": "Implement", "agent_id": "backend_implementer", "order": 2},
    {"key": "verify", "name": "Verify", "agent_id": "verifier", "order": 3},
    {"key": "review", "name": "Review", "agent_id": "architecture_reviewer", "order": 4},
    {"key": "gate", "name": "Gate", "agent_id": "gatekeeper", "order": 5, "stage_type": "gate"},
    {"key": "done", "name": "Done", "order": 6, "terminal": True},
]

TESTS_PY = """
def test_reads_width():
    assert True


def test_names_the_arm():
    assert 1 == 2
"""


@pytest.fixture(name="checkout")
def checkout_fixture(tmp_path: Path) -> Path:
    """A real git checkout holding one passing and one failing test."""
    (tmp_path / "server" / "tests").mkdir(parents=True)
    (tmp_path / "server" / "tests" / "test_arms.py").write_text(TESTS_PY)
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "init"]):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, env={**env, "PATH": "/usr/bin:/bin"}
        )
    return tmp_path


def _profile(commands: list[CriterionTestCommand]) -> OrchestrationProfile:
    return OrchestrationProfile(
        slug="t", name="t", gates=GatesConfig(criterion_test_commands=commands)
    )


PYTEST = CriterionTestCommand(
    prefix="server/",
    command=f"{sys.executable} -m pytest -q -p no:cacheprovider {{tests}}",
    strip_prefix=False,
)


@pytest.fixture(name="env")
def env_fixture(checkout: Path):
    """Point the check at the throwaway checkout and a pytest runner."""
    with (
        patch("loregarden.services.criterion_check.resolve_ticket_root", return_value=checkout),
        patch(
            "loregarden.services.named_tests.resolve_orchestration_profile",
            return_value=_profile([PYTEST]),
        ) as profile,
    ):
        yield profile


#: Blobert TDD's spine: no verify stage; its gate is the AC gatekeeper, then an
#: optional playtest a person signs.
BLOBERT_SHAPE = [
    {"key": "implement", "name": "Implement", "agent_id": "core_simulation", "order": 1},
    {"key": "script_review", "name": "Review", "agent_id": "static_qa", "order": 2},
    {
        "key": "ac_gate",
        "name": "AC Gate",
        "agent_id": "ac_gatekeeper",
        "order": 3,
        "stage_type": "gate",
    },
    {"key": "playtest", "name": "Playtest", "agent_id": "", "order": 4, "optional": True},
    {"key": "learning", "name": "Learning", "agent_id": "learning", "order": 5},
    {"key": "done", "name": "Done", "order": 6, "terminal": True},
]


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    """A feature under a milestone, every stage before its gate done: about to enter it."""
    return _ticket_on(db_session, V3_SHAPE, through_gate=False)


@pytest.fixture(name="blobert_ticket")
def blobert_ticket_fixture(db_session: Session) -> Ticket:
    """A Blobert TDD feature whose AC gate just passed: about to enter playtest."""
    return _ticket_on(db_session, BLOBERT_SHAPE, through_gate=True)


def _ticket_on(session: Session, shape: list[dict], *, through_gate: bool) -> Ticket:
    db_session = session
    seed_database(db_session)
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    template = WorkflowTemplate(
        slug="criteria-shape", name="criteria shape", stages_json=json.dumps(shape)
    )
    db_session.add(template)
    db_session.flush()
    workspace.workflow_template_id = template.id
    db_session.add(workspace)
    db_session.commit()
    milestone = make_workspace_ticket(db_session, "cg-milestone")
    milestone.work_item_type = WorkItemType.MILESTONE
    ticket = make_workspace_ticket(db_session, "cg-ticket")
    ticket.work_item_type = WorkItemType.FEATURE
    ticket.parent_ticket_id = milestone.id
    ticket.acceptance_criteria_json = serialize_criteria(CRITERIA)
    db_session.add_all([milestone, ticket])
    db_session.commit()
    OrchestrationService(db_session).ensure_workflow_instance(ticket, commit=True)
    instance = workflow_instance_for(db_session, ticket.id)
    _, stages = resolve_ticket_stages(db_session, ticket)
    gate = gate_of(stages)
    for stage in stages:
        if stage.order < gate.order or (through_gate and stage.order == gate.order):
            set_stage_status(ticket, instance, stages, stage.key, StageStatus.DONE)
    db_session.add_all([ticket, instance])
    db_session.commit()
    return ticket


def _next(session: Session, ticket: Ticket) -> str:
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    return next_executable_stage(stages, parse_stage_map(instance, stages))


def _met(session: Session, ticket: Ticket, criterion: str, test: str) -> None:
    settle_met(
        session,
        ticket,
        criterion,
        tests=[test],
        evidence_artifact_id=None,
        commit_sha="",
        settled_by="run:v",
        reason="r",
    )


def _decisions(session: Session, ticket: Ticket) -> list[str]:
    rows = session.exec(
        select(DomainEvent).where(
            DomainEvent.ticket_id == ticket.id, DomainEvent.type == EventType.ORCHESTRATOR_DECISION
        )
    ).all()
    return [row.payload_json for row in rows]


def _orch_run(session: Session, ticket: Ticket) -> OrchestrationRun:
    run = OrchestrationRun(
        run_code=f"o-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        profile_slug="loregarden",
        driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
        status=OrchestrationRunStatus.RUNNING,
        started_at=utcnow(),
    )
    session.add(run)
    session.commit()
    return run


def test_the_check_is_due_only_on_entering_the_gate_after_verify(db_session, ticket):
    _, stages = resolve_ticket_stages(db_session, ticket)
    gate = gate_of(stages)
    assert gate.key == "gate"
    stage_map = parse_stage_map(workflow_instance_for(db_session, ticket.id), stages)
    assert check_due(stages, stage_map, gate)
    assert not check_due(stages, stage_map, next(s for s in stages if s.key == "review"))


def test_the_gate_is_not_entered_with_a_criterion_unanswered(db_session, ticket, env):
    assert _next(db_session, ticket) == "gate"
    blocked = check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    assert not blocked
    assert _next(db_session, ticket) == "verify"
    assert any("criteria_sent_to_verify" in p for p in _decisions(db_session, ticket))


def test_criteria_met_by_tests_that_pass_at_head_let_the_gate_run(db_session, ticket, env):
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    carrier = make_workspace_ticket(db_session, "cg-carrier")
    carrier.acceptance_criteria_json = serialize_criteria([CRITERIA[1]])
    db_session.add(carrier)
    db_session.commit()
    record_delegation(
        db_session, ticket, CRITERIA[1], target=carrier, settled_by="operator", reason="r"
    )
    db_session.commit()

    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    assert _next(db_session, ticket) == "gate"
    checked = [p for p in _decisions(db_session, ticket) if "criteria_checked" in p]
    assert checked and "test_reads_width" in checked[0]


def test_a_named_test_that_fails_at_head_is_a_gap(db_session, ticket, env):
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    assert _next(db_session, ticket) == "verify"
    sent = next(p for p in _decisions(db_session, ticket) if "criteria_sent_to_verify" in p)
    assert "1 acceptance criteria" in sent


def test_a_named_test_that_does_not_exist_is_a_gap(db_session, ticket, env):
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_never_written")
    check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    assert _next(db_session, ticket) == "verify"


def test_tests_no_command_runs_are_reported_as_not_rerun(db_session, ticket, env):
    env.return_value = _profile([])
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    # Fails if run, but nothing runs it: it is only checked to exist, and said so.
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    checked = next(p for p in _decisions(db_session, ticket) if "criteria_checked" in p)
    assert "only checked to exist" in checked


def test_gaps_verify_could_not_answer_split_off_to_a_sibling(db_session, ticket, env):
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    run = _orch_run(db_session, ticket)
    check_criteria_if_due(db_session, run, ticket)  # sent to verify
    instance = workflow_instance_for(db_session, ticket.id)
    _, stages = resolve_ticket_stages(db_session, ticket)
    set_stage_status(
        ticket, instance, stages, "verify", StageStatus.DONE
    )  # verify answered nothing
    db_session.add_all([ticket, instance])
    db_session.commit()

    assert not check_criteria_if_due(db_session, run, ticket)  # the same gap: split

    row = settlements_of(db_session, ticket)[CRITERIA[1]]
    assert row.disposition is CriterionDisposition.DELEGATED and row.by_split
    split = db_session.get(Ticket, row.delegated_to_ticket_id)
    assert split.parent_ticket_id == ticket.parent_ticket_id
    assert load_criteria(split.acceptance_criteria_json) == [CRITERIA[1]]
    assert not check_criteria_if_due(db_session, run, ticket)
    assert _next(db_session, ticket) == "gate"


def test_a_criterion_that_fails_again_after_a_split_goes_to_a_person(db_session, ticket, env):
    origin = make_workspace_ticket(db_session, "cg-origin")
    origin.acceptance_criteria_json = serialize_criteria([CRITERIA[1]])
    db_session.add(origin)
    db_session.commit()
    record_delegation(
        db_session,
        origin,
        CRITERIA[1],
        target=ticket,
        settled_by="control_plane",
        reason="r",
        by_split=True,
    )
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    run = _orch_run(db_session, ticket)
    check_criteria_if_due(db_session, run, ticket)
    instance = workflow_instance_for(db_session, ticket.id)
    _, stages = resolve_ticket_stages(db_session, ticket)
    set_stage_status(ticket, instance, stages, "verify", StageStatus.DONE)
    db_session.add_all([ticket, instance])
    db_session.commit()

    assert check_criteria_if_due(db_session, run, ticket)
    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.DECISION


def test_tests_that_cannot_run_block_as_the_environment_not_as_rework(db_session, ticket, env):
    env.return_value = _profile(
        [CriterionTestCommand(prefix="server/", command="definitely-not-a-command-xyz {tests}")]
    )
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_reads_width")
    assert check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    db_session.refresh(ticket)
    assert ticket.block_kind is BlockKind.HARNESS


def test_the_detector_reports_a_ticket_done_with_a_criterion_unanswered(db_session, ticket):
    _orch_run(db_session, ticket)
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    ticket.state = TicketState.DONE
    db_session.add(ticket)
    db_session.commit()

    found = done_tickets_with_unsettled_criteria(db_session)
    assert [v.ticket_id for v in found] == [ticket.id]
    assert "1 criteria" in found[0].detail

    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    assert done_tickets_with_unsettled_criteria(db_session) == []


@pytest.mark.parametrize(
    ("started_at", "reported"),
    [(datetime(2026, 11, 7, 11, 44), False), (datetime(2026, 11, 8, 0, 0), True)],
    ids=["the morning the check landed", "the first whole day after"],
)
def test_the_bound_is_the_day_after_the_check_landed(db_session, ticket, started_at, reported):
    """#813 merged at 18:29 UTC on 2026-11-07. lg-milestone-that-1216's last run
    started at 11:44 that morning, before the check existed, and a midnight bound
    reported it as a falsified guard."""
    run = _orch_run(db_session, ticket)
    run.started_at = started_at
    ticket.state = TicketState.DONE
    db_session.add_all([run, ticket])
    db_session.commit()

    found = [v.ticket_id for v in done_tickets_with_unsettled_criteria(db_session)]
    assert found == ([ticket.id] if reported else [])
    assert DONE_TICKETS_HAVE_SETTLED_CRITERIA.since == date(2026, 11, 8)


def test_a_split_shows_in_the_digest_of_the_tree_above_it(db_session, ticket, env):
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    run = _orch_run(db_session, ticket)
    check_criteria_if_due(db_session, run, ticket)
    instance = workflow_instance_for(db_session, ticket.id)
    _, stages = resolve_ticket_stages(db_session, ticket)
    set_stage_status(ticket, instance, stages, "verify", StageStatus.DONE)
    db_session.add_all([ticket, instance])
    db_session.commit()
    check_criteria_if_due(db_session, run, ticket)

    milestone = db_session.get(Ticket, ticket.parent_ticket_id)
    digest = auto_decisions_under(db_session, milestone)
    split = db_session.get(
        Ticket, settlements_of(db_session, ticket)[CRITERIA[1]].delegated_to_ticket_id
    )
    assert [(d.external_id, d.decision.value, d.related_external_id) for d in digest] == [
        (ticket.external_id, "split_criteria", split.external_id)
    ]


def test_a_test_no_command_reruns_must_still_exist(db_session, ticket, env):
    env.return_value = _profile([])
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_never_written")
    check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    assert _next(db_session, ticket) == "verify"


def _set(session: Session, ticket: Ticket, key: str, status: StageStatus) -> None:
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, key, status)
    session.add_all([ticket, instance])
    session.commit()


def _due(session: Session, ticket: Ticket, key: str) -> bool:
    _, stages = resolve_ticket_stages(session, ticket)
    stage_map = parse_stage_map(workflow_instance_for(session, ticket.id), stages)
    return check_due(stages, stage_map, next(s for s in stages if s.key == key))


def test_a_blobert_ticket_is_checked_on_leaving_its_ac_gate(db_session, blobert_ticket):
    assert _next(db_session, blobert_ticket) == "playtest"
    assert _due(db_session, blobert_ticket, "playtest")
    assert not _due(db_session, blobert_ticket, "ac_gate")


def test_a_ruled_out_playtest_moves_the_check_to_the_stage_after_it(db_session, blobert_ticket):
    _set(db_session, blobert_ticket, "playtest", StageStatus.WONT_DO)
    assert _due(db_session, blobert_ticket, "learning")


def test_a_blobert_ticket_is_checked_once_after_its_gate(db_session, blobert_ticket):
    _set(db_session, blobert_ticket, "playtest", StageStatus.AWAITING)
    assert not _due(db_session, blobert_ticket, "playtest")
    _set(db_session, blobert_ticket, "playtest", StageStatus.DONE)
    assert not _due(db_session, blobert_ticket, "learning")


def test_a_blobert_ticket_cannot_pass_its_ac_gate_with_a_criterion_unanswered(
    db_session, blobert_ticket, env
):
    _met(db_session, blobert_ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    assert not check_criteria_if_due(
        db_session, _orch_run(db_session, blobert_ticket), blobert_ticket
    )
    assert _next(db_session, blobert_ticket) == "ac_gate"
    sent = next(p for p in _decisions(db_session, blobert_ticket) if "criteria_sent_to_verify" in p)
    assert "1 acceptance criteria" in sent
    assert latest_rework_context(db_session, blobert_ticket, "ac_gate").startswith(
        "Before 'playtest'"
    )


def test_a_blobert_ticket_with_every_criterion_met_goes_on_past_its_gate(
    db_session, blobert_ticket, env
):
    _met(db_session, blobert_ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, blobert_ticket, CRITERIA[1], "server/tests/test_arms.py::test_reads_width")
    assert not check_criteria_if_due(
        db_session, _orch_run(db_session, blobert_ticket), blobert_ticket
    )
    assert _next(db_session, blobert_ticket) == "playtest"
    assert any("criteria_checked" in p for p in _decisions(db_session, blobert_ticket))


def test_the_detector_covers_a_blobert_ticket_done_with_a_criterion_unanswered(
    db_session, blobert_ticket
):
    _orch_run(db_session, blobert_ticket)
    blobert_ticket.state = TicketState.DONE
    db_session.add(blobert_ticket)
    db_session.commit()
    assert [v.ticket_id for v in done_tickets_with_unsettled_criteria(db_session)] == [
        blobert_ticket.id
    ]


def test_blobert_reruns_a_criterions_python_tests_through_its_asset_environment():
    commands = load_profile_from_path(orchestration_dir() / "blobert.yaml").gates
    by_prefix = {c.prefix: c for c in commands.criterion_test_commands}
    asset = "asset_generation/python/tests/test_cage.py::test_counts"
    ci = "tests/ci/test_gates.py::test_blocks"

    assert (
        _runner_for(asset, commands.criterion_test_commands)
        is by_prefix["asset_generation/python/"]
    )
    assert _runner_for(ci, commands.criterion_test_commands) is by_prefix["tests/ci/"]
    assert shlex.split(_render(by_prefix["asset_generation/python/"], [asset]))[-1] == asset
    assert shlex.split(_render(by_prefix["tests/ci/"], [ci]))[-1] == ci
    # Godot tests have no per-test runner: they are only checked to exist.
    assert (
        _runner_for("tests/movement/test_dash.gd::test_cooldown", commands.criterion_test_commands)
        is None
    )


def test_loregarden_reruns_a_criterions_jest_tests_through_the_client_runner():
    profile = load_profile_from_path(orchestration_dir() / "loregarden.yaml")
    commands = profile.gates.criterion_test_commands
    test_id = 'client/src/lib/__tests__/criterionJest.test.ts::"refuses an id with no test name"'

    runner = _runner_for(test_id, commands)

    assert runner is not None and runner.prefix == "client/"
    argv = shlex.split(_render(runner, [test_id]))
    assert argv == ["node", "client/scripts/criterion-jest.cjs", test_id]
    assert (orchestration_dir().parents[1] / argv[1]).is_file()


def test_loremaker_reruns_a_criterions_server_tests_by_id():
    commands = load_profile_from_path(orchestration_dir() / "loremaker.yaml").gates
    test_id = "server/loremaker/loremaker/terminus/tests/unit/test_ledger.py::test_appends"

    runner = _runner_for(test_id, commands.criterion_test_commands)

    assert runner is not None
    assert shlex.split(_render(runner, [test_id])) == ["sh", "ci/scripts/pytest_by_id.sh", test_id]
    # No jest-by-name runner there yet: a client test is only checked to exist.
    client = 'client/src/a.test.ts::"renders"'
    assert _runner_for(client, commands.criterion_test_commands) is None


ACQUIRE = "loregarden.services.named_tests.acquire_gate_capacity"


def test_a_criteria_check_that_cannot_get_capacity_blocks_as_harness(db_session, ticket, env):
    """lg-machine-resource-2621: the refusal escaped as the orchestrator stopping, filed WORK."""
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    refused = GateCapacityUnavailable(
        "Gate commands for criteria check did not run: no service host capacity "
        "(the line stopped moving)"
    )
    with patch(ACQUIRE, side_effect=refused):
        blocked = check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    assert blocked
    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HARNESS
    assert CAPACITY_UNAVAILABLE_PREFIX in ticket.blocking_issues


def test_the_criteria_check_claims_under_its_runs_parent_lease(db_session, ticket, env):
    """A top-level claim queued behind the capacity its own orchestration held."""
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    run = _orch_run(db_session, ticket)
    parent = DockerLease(holder_label="parent", orchestration_run_id=run.id)
    with (
        patch("loregarden.services.named_tests.parent_lease_for", return_value=parent),
        patch(ACQUIRE, return_value=GateLease()) as acquire,
    ):
        check_criteria_if_due(db_session, run, ticket)
    acquire.assert_called_once()
    assert acquire.call_args.kwargs["parent_lease_id"] == parent.id
    assert acquire.call_args.kwargs["orchestration_run_id"] == run.id


@pytest.fixture(name="settled_in_october")
def settled_in_october_fixture(db_session, blobert_ticket):
    """blob-core-absorption-132: `ac_gate` ran 2026-10-02, the ticket resumed at a
    later stage on 2026-12-05 and finished there."""
    _orch_run(db_session, blobert_ticket)
    blobert_ticket.state = TicketState.DONE
    db_session.add(blobert_ticket)
    db_session.commit()
    assert [v.ticket_id for v in done_tickets_with_unsettled_criteria(db_session)] == [
        blobert_ticket.id
    ], "setup: done, driven since, unsettled, no settler run yet"
    gate_run = make_agent_run(
        db_session,
        workspace_id=blobert_ticket.workspace_id,
        ticket_id=blobert_ticket.id,
        run_code="run-ac-gate-october",
        agent_id="ac_gatekeeper",
        stage_key="ac_gate",
    )
    gate_run.created_at = datetime(2026, 10, 2, 0, 0)
    db_session.add(gate_run)
    db_session.commit()
    return blobert_ticket, gate_run


def test_a_ticket_whose_settling_stage_ran_only_before_the_check_is_backlog(
    db_session, settled_in_october
):
    """Driven since the check is not checked since: no stage it guards was left."""
    assert done_tickets_with_unsettled_criteria(db_session) == []


def test_a_settling_stage_run_since_the_check_holds_it_again(db_session, settled_in_october):
    ticket, _ = settled_in_october
    rerun = make_agent_run(
        db_session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code="run-ac-gate-december",
        agent_id="ac_gatekeeper",
        stage_key="ac_gate",
    )
    rerun.created_at = datetime(2026, 12, 5, 14, 0)
    db_session.add(rerun)
    db_session.commit()

    assert [v.ticket_id for v in done_tickets_with_unsettled_criteria(db_session)] == [ticket.id]
