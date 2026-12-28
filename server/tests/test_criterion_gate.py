"""A ticket enters its gate only with every acceptance criterion answered for.

The check reruns the tests each criterion names, at HEAD, in a real checkout:
a throwaway git repo with real test files, run by a real command. A test that
was not rerun is never reported as one that was.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.config import settings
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
from loregarden.services.criterion_check import check_criteria
from loregarden.services.criterion_gate import check_criteria_if_due
from loregarden.services.criterion_gate_stages import check_due, gate_of
from loregarden.services.criterion_ledger import (
    GapKind,
    record_delegation,
    settle_met,
    settlements_of,
)
from loregarden.services.gates.gate_capacity import GateCapacityUnavailable, GateLease
from loregarden.services.named_tests import (
    _render,
    _runner_for,
    files_of,
    unrerun_lines,
    unrerun_note,
)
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
from tests.repo_paths import OWN_CHECKOUT_ROOT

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
        # The rerun is a real child pytest, and autoloading this venv's plugins
        # (xdist, hypothesis, rerunfailures, timeout, anyio, asyncio) was most
        # of its cost; the throwaway checkout's tests need none of them.
        patch.dict(os.environ, {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}),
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


ASSET_BACKEND_PREFIX = "asset_generation/web/backend/tests/"


#: The profiles of the checkout these tests ship in. NOT `orchestration_dir()`,
#: which is `settings.repo_root / agent_context / orchestration`: the CLI and the
#: dev server point `repo_root` at the primary checkout to reach the shared
#: database, and the criteria check reruns a branch's named tests under that same
#: setting, so an assertion about a file this branch edited must not read it
#: through `repo_root`. Production code is right to use `orchestration_dir()`:
#: it wants the primary checkout's profile on purpose.
CHECKOUT_ROOT = OWN_CHECKOUT_ROOT
CHECKOUT_ORCHESTRATION_DIR = CHECKOUT_ROOT / "agent_context" / "orchestration"


def test_blobert_reruns_a_criterions_python_tests_through_its_asset_environment():
    """AC1/AC3: every blobert prefix routes, and the asset-editor backend one renders bare.

    The backend entry is the one blob-sprite-studio-181's 162 named tests fell
    through: they matched no prefix, so the gate reported them as only checked
    to exist. AC1 is that the id reaches a runner; AC2's failure mechanism is
    `test_a_failing_rerun_is_a_tests_failed_gap`, which this routing feeds.
    """
    commands = load_profile_from_path(CHECKOUT_ORCHESTRATION_DIR / "blobert.yaml").gates
    entries = commands.criterion_test_commands
    by_prefix = {c.prefix: c for c in entries}
    asset = "asset_generation/python/tests/test_cage.py::test_counts"
    ci = "tests/ci/test_gates.py::test_blocks"
    backend = f"{ASSET_BACKEND_PREFIX}test_sprite_source_codex.py::test_x"

    assert (
        _runner_for(asset, commands.criterion_test_commands)
        is by_prefix["asset_generation/python/"]
    )
    assert _runner_for(ci, commands.criterion_test_commands) is by_prefix["tests/ci/"]
    assert _runner_for(backend, entries) is by_prefix[ASSET_BACKEND_PREFIX]
    assert shlex.split(_render(by_prefix["asset_generation/python/"], [asset]))[-1] == asset
    assert shlex.split(_render(by_prefix["tests/ci/"], [ci]))[-1] == ci
    # Godot tests have no per-test runner: they are only checked to exist.
    assert (
        _runner_for("tests/movement/test_dash.gd::test_cooldown", commands.criterion_test_commands)
        is None
    )

    argv = shlex.split(_render(by_prefix[ASSET_BACKEND_PREFIX], [backend]))
    assert argv[-1] == backend
    # `-c asset_generation/python/pyproject.toml` would inject python/'s regular
    # `tests` package and shadow the backend namespace package its conftest pins;
    # `cd`/`bash -c` would be re-split by run_verify_command after _render quoted
    # each id. Measured at blobert main 2026-11-26: the bare form passes.
    assert "-c" not in argv
    assert "--rootdir" not in argv
    assert "cd" not in argv
    assert argv[0] == "bash" and argv[1] == "ci/scripts/asset_python.sh"


def test_the_backend_prefix_is_last_and_overlaps_neither_existing_blobert_prefix():
    """AC3: `_runner_for` takes the FIRST match, so a new prefix that shadows one is a regression."""
    entries = load_profile_from_path(CHECKOUT_ORCHESTRATION_DIR / "blobert.yaml").gates
    prefixes = [c.prefix for c in entries.criterion_test_commands]

    assert prefixes[-1] == ASSET_BACKEND_PREFIX
    assert prefixes[:2] == ["asset_generation/python/", "tests/ci/"]
    for other in prefixes[:-1]:
        assert not ASSET_BACKEND_PREFIX.startswith(other)
        assert not other.startswith(ASSET_BACKEND_PREFIX)


def test_no_profile_has_two_identical_criterion_test_commands():
    """AC3: `_plan` groups by `commands.index(runner)`, which collapses two equal entries into one.

    blobert's new command string is byte-identical to its `tests/ci/` one, so
    only the prefix keeps `.index()` unambiguous. An entry equal in every field
    would silently merge two groups and attribute one group's failure to both.
    """
    profiles = sorted(CHECKOUT_ORCHESTRATION_DIR.glob("*.yaml"))
    assert profiles, "no orchestration profiles found to check"
    seen_multi = False
    for path in profiles:
        entries = load_profile_from_path(path).gates.criterion_test_commands
        seen_multi = seen_multi or len(entries) > 1
        for index, entry in enumerate(entries):
            later = entries[index + 1 :]
            assert entry not in later, f"{path.name}: duplicate criterion_test_commands entry"
            assert [c.prefix for c in later].count(entry.prefix) == 0
    assert seen_multi, "every profile had at most one entry: the duplicate check proved nothing"
    # The pair this ticket creates: same command string, different prefix.
    blobert = load_profile_from_path(CHECKOUT_ORCHESTRATION_DIR / "blobert.yaml")
    commands = blobert.gates.criterion_test_commands
    by_prefix = {c.prefix: c for c in commands}
    assert by_prefix["tests/ci/"].command == by_prefix[ASSET_BACKEND_PREFIX].command
    assert commands.index(by_prefix["tests/ci/"]) != commands.index(by_prefix[ASSET_BACKEND_PREFIX])


def test_loregarden_reruns_a_criterions_jest_tests_through_the_client_runner():
    profile = load_profile_from_path(CHECKOUT_ORCHESTRATION_DIR / "loregarden.yaml")
    commands = profile.gates.criterion_test_commands
    test_id = 'client/src/lib/__tests__/criterionJest.test.ts::"refuses an id with no test name"'

    runner = _runner_for(test_id, commands)

    assert runner is not None and runner.prefix == "client/"
    argv = shlex.split(_render(runner, [test_id]))
    assert argv == ["node", "client/scripts/criterion-jest.cjs", test_id]
    assert (CHECKOUT_ROOT / argv[1]).is_file()


def test_loremaker_reruns_a_criterions_server_tests_by_id():
    commands = load_profile_from_path(CHECKOUT_ORCHESTRATION_DIR / "loremaker.yaml").gates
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


# --- The unrerun report: ids named by file, not counted (AC4-AC12) ----------


def test_files_of_is_empty_and_says_nothing_for_no_ids():
    """AC11: the common case (28 of 35 live events). An empty list must read as no gap at all."""
    assert files_of([]) == []
    assert unrerun_note([]) == ""
    assert unrerun_lines([]) == []


def test_files_of_counts_ids_as_given_and_orders_by_count_then_path():
    """AC7/AC12: count descending, then path ascending; duplicates counted, nothing dropped.

    `z/` carries the most tests and sorts last alphabetically, so a path-only
    sort fails here; `a/` before `b/` fails a count-only sort. The repeated id
    is the live shape: two criteria naming the same test (162 ids / 97 unique,
    2026-11-24).
    """
    ids = [
        "z/test_many.py::t1",
        "b/test_two.py::t",
        "z/test_many.py::t2",
        "a/test_one.py::t",
        "z/test_many.py::t2",
    ]

    # `z/` sorts last alphabetically and carries the most tests, so a path-only
    # order fails; `b/` is inserted before `a/` and ties with it on count, so a
    # count-only order (a stable sort keeping insertion order) fails too.
    assert files_of(ids) == [("z/test_many.py", 3), ("a/test_one.py", 1), ("b/test_two.py", 1)]
    assert sum(n for _, n in files_of(ids)) == len(ids)


def test_files_of_keeps_an_id_with_no_test_name_as_its_own_file():
    """AC12: a bare path or a Godot entry is one file with one test, never an empty bucket."""
    assert files_of(["tests/movement/test_dash.gd"]) == [("tests/movement/test_dash.gd", 1)]
    assert unrerun_lines(["tests/movement/test_dash.gd"]) == [
        "- tests/movement/test_dash.gd — 1 test"
    ]
    # `split_test_id` gives this one an empty path; `or id` keeps it visible
    # rather than merging every such id into one "" bucket.
    assert files_of(["::test_orphan"]) == [("::test_orphan", 1)]
    assert all(path for path, _ in files_of(["::test_orphan", "tests/a.gd"]))


def test_the_note_names_the_test_count_and_the_file_count():
    """AC5: a bare test count is the defect; the sentence carries both numbers."""
    two_files = ["a/test_one.py::t", "b/test_two.py::t"]

    assert unrerun_note(two_files) == (
        "2 tests across 2 files were only checked to exist: no command reruns them."
    )
    # `file` is singular at one file, and `tests` only at one test: operator
    # question 389d5034 overrode AC5's original literal ("1 tests across 1
    # file") in favour of singularizing both, and AC5 now says so.
    assert unrerun_note(["a/test_one.py::t", "a/test_one.py::u"]) == (
        "2 tests across 1 file were only checked to exist: no command reruns them."
    )
    assert unrerun_note(["a/test_one.py::t"]) == (
        "1 test across 1 file were only checked to exist: no command reruns them."
    )
    # Weakness this kills: a singular word chosen from the FILE count rather
    # than the test count renders both of the above correctly only if it reads
    # `len(ids)`. The 2-tests-in-1-file case above fails a files-driven branch
    # ("2 test across 1 file"); this one fails a files-driven branch that is
    # right by coincidence only when the two counts agree.
    assert unrerun_note(["a/t.py::x", "b/t.py::y"]).startswith("2 tests across 2 files")


def test_the_live_2026_11_26_event_renders_its_measured_sentence():
    """AC5: the measured case the spec pins — 95 ids over 7 files."""
    ids = [f"dir{i % 7}/test_x.py::test_{i}" for i in range(95)]

    assert unrerun_note(ids) == (
        "95 tests across 7 files were only checked to exist: no command reruns them."
    )


def test_each_file_is_one_bulleted_line_naming_the_path_and_its_count():
    """AC8: a markdown list, one name and one count per line — not a table, not a sentence."""
    ids = ["a/test_one.py::t", "a/test_one.py::u", "b/test_two.py::t"]

    assert unrerun_lines(ids) == ["- a/test_one.py — 2 tests", "- b/test_two.py — 1 test"]
    # A table would be the wrong layout for one name and one count (AC8), and a
    # comma-joined sentence would not be a list at all.
    assert "|" not in "".join(unrerun_lines(ids))
    assert all(line.startswith("- ") for line in unrerun_lines(ids))
    # The lines take `files_of`'s order, not an order of their own.
    unordered = ["z/t.py::a", "b/t.py::a", "z/t.py::b", "a/t.py::a"]
    assert unrerun_lines(unordered) == [
        "- z/t.py — 2 tests",
        "- a/t.py — 1 test",
        "- b/t.py — 1 test",
    ]


def test_the_file_list_is_uncapped_and_never_truncated():
    """AC7: a silent cap here would reproduce the bug being fixed."""
    ids = [f"dir{i:03d}/test_x.py::test_x" for i in range(60)]

    lines = unrerun_lines(ids)

    assert len(lines) == 60
    assert len(files_of(ids)) == 60
    joined = "\n".join(lines)
    for giveaway in ("...", "…", "more", "and 1", "truncat"):
        assert giveaway not in joined
    assert lines[0] == "- dir000/test_x.py — 1 test"
    assert lines[-1] == "- dir059/test_x.py — 1 test"


def test_the_report_helpers_are_deterministic():
    """Same ids, same report: nothing here may depend on dict or set iteration order."""
    ids = ["b/test_two.py::t", "a/test_one.py::t", "a/test_one.py::u", "c/test_three.py::t"]

    # The order is total (count descending, then path ascending), so reversing
    # the input may not change the report: a tie broken by insertion order would.
    assert files_of(ids) == files_of(list(reversed(ids)))
    assert unrerun_lines(ids) == unrerun_lines(list(reversed(ids)))
    assert unrerun_note(ids) == unrerun_note(list(reversed(ids)))
    assert files_of(ids) == [("a/test_one.py", 2), ("b/test_two.py", 1), ("c/test_three.py", 1)]


def _payload(session, ticket: Ticket, decision: str) -> dict:
    """The newest decision payload of one kind, as the dict the client reads."""
    payloads = [json.loads(p) for p in _decisions(session, ticket)]
    return next(p for p in payloads if p.get("decision") == decision)


def test_the_criteria_checked_line_names_tests_and_files_and_lists_them_in_detail(
    db_session, ticket, env
):
    """AC5/AC9/AC12: one sentence with both counts; the per-file list rides `detail`.

    Both criteria are settled on tests in the same file and nothing runs them,
    so this is also the live duplicate shape: 2 ids, 1 file.
    """
    env.return_value = _profile([])
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")

    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)

    payload = _payload(db_session, ticket, "criteria_checked")
    assert payload["reason"] == (
        "Every acceptance criterion is answered for; 0 tests passed a rerun at HEAD. "
        "2 tests across 1 file were only checked to exist: no command reruns them."
    )
    assert payload["detail"] == "- server/tests/test_arms.py — 2 tests"
    # `decisionDetail` (client/src/utils/ticketHistory.ts) reads `files_read`
    # first and would shadow the list; the raw ids stay as the evidence.
    assert "files_read" not in payload
    assert sorted(payload["not_rerun"]) == [
        "server/tests/test_arms.py::test_names_the_arm",
        "server/tests/test_arms.py::test_reads_width",
    ]
    assert payload["rerun"] == []


def test_the_criteria_checked_line_adds_nothing_when_every_test_was_rerun(db_session, ticket, env):
    """AC11: the suffix-free sentence stays byte-identical, and `detail` is ABSENT, not "".

    An empty `detail` would still reach `decisionDetail` and open a disclosure
    showing nothing, so a report of no gap would look like a gap report.
    """
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_reads_width")

    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)

    payload = _payload(db_session, ticket, "criteria_checked")
    assert payload["reason"] == (
        "Every acceptance criterion is answered for; 1 tests passed a rerun at HEAD."
    )
    assert "detail" not in payload
    assert payload["not_rerun"] == []


def test_a_single_unrerun_test_is_named_in_the_singular_end_to_end(
    db_session, ticket, env, checkout: Path
):
    """AC5/AC12 at M == 1, the case operator question 389d5034 settled.

    One criterion is met by a test a command reruns, the other by a test that
    exists and that nothing runs, so this is the smallest real gap: 1 test, 1
    file. Both singular words have to come out at once, and the per-file line
    agrees with the sentence.

    Weakness this exposes: the unit test for `unrerun_note` can be satisfied
    while the sentence `_record_checked` actually records is assembled from a
    different (older, count-only) string. This asserts the recorded reason.
    """
    (checkout / "client" / "src").mkdir(parents=True)
    (checkout / "client" / "src" / "thing.test.ts").write_text("it('renders', () => {});\n")
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "client/src/thing.test.ts::renders")

    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)

    payload = _payload(db_session, ticket, "criteria_checked")
    assert payload["reason"] == (
        "Every acceptance criterion is answered for; 1 tests passed a rerun at HEAD. "
        "1 test across 1 file were only checked to exist: no command reruns them."
    )
    assert payload["detail"] == "- client/src/thing.test.ts — 1 test"
    assert payload["not_rerun"] == ["client/src/thing.test.ts::renders"]
    assert payload["rerun"] == ["server/tests/test_arms.py::test_reads_width"]


@pytest.mark.slow(
    reason="runs the criteria check twice, once for the gap and once through the gate, "
    "and each spawns a real child pytest per criterion: a real non-zero exit is what AC2 proves"
)
def test_a_failing_rerun_is_a_tests_failed_gap(db_session, ticket, env):
    """AC2: a routed group whose command exits non-zero is a gap, so the gate is not entered.

    Measured once against blobert's real suite at main, 2026-11-26: a temporary
    failing test under asset_generation/web/backend/tests/ returned `1 failed`,
    exit 1. AC1's routing test is what gets that folder to this mechanism.
    """
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_names_the_arm")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_arms.py::test_reads_width")

    check = check_criteria(db_session, ticket)

    assert not check.passed
    assert [(g.criterion, g.kind) for g in check.gaps] == [(CRITERIA[0], GapKind.TESTS_FAILED)]
    assert check.not_rerun == []
    assert check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket) is False
    assert _next(db_session, ticket) == "verify"


def test_two_unrerun_files_are_two_lines_and_a_plural_file_count(
    db_session, ticket, env, checkout: Path
):
    """AC8/AC9: `detail` is newline-joined, not comma-joined — with one file the two agree.

    Also the only place the note's plural `files` is exercised end to end.
    """
    env.return_value = _profile([])
    (checkout / "server" / "tests" / "test_legs.py").write_text("def test_strides():\n    pass\n")
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_legs.py::test_strides")

    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)

    payload = _payload(db_session, ticket, "criteria_checked")
    assert payload["reason"].endswith(
        "2 tests across 2 files were only checked to exist: no command reruns them."
    )
    assert (
        payload["detail"]
        == "- server/tests/test_arms.py — 1 test\n- server/tests/test_legs.py — 1 test"
    )
    assert payload["detail"].count("\n") == 1
    assert ", " not in payload["detail"]


#: blobert.yaml's new entry, as the three profile assertions above expect it.
BACKEND_ENTRY_BLOCK = (
    "    - prefix: asset_generation/web/backend/tests/\n"
    "      command: bash ci/scripts/asset_python.sh -m pytest -q -p no:cacheprovider {tests}\n"
    "      strip_prefix: false\n"
)


def _orchestration_as_main_has_it(root: Path) -> None:
    """Copy agent_context/orchestration into `root`, minus this branch's new entry.

    That is what `settings.repo_root` points at during the criteria check's own
    rerun: the gate runs a branch's tests with LOREGARDEN_REPO_ROOT set to the
    PRIMARY checkout, which is on main and has no backend entry yet.
    """
    dest = root / "agent_context" / "orchestration"
    dest.mkdir(parents=True)
    for path in sorted(orchestration_dir().glob("*.yaml")):
        (dest / path.name).write_text(path.read_text().replace(BACKEND_ENTRY_BLOCK, ""))


def test_the_profile_assertions_read_the_checkout_the_tests_ship_in(tmp_path: Path):
    """A test asserting on a repo file must read THIS checkout's copy of it.

    `orchestration_dir()` is `settings.repo_root / agent_context / orchestration`,
    and `repo_root` is not the checkout a test ships in: the CLI and the dev
    server point it at the primary checkout to reach the shared database, and
    the criteria check reruns a branch's named tests under that same setting. So
    the three assertions over blobert.yaml above read a file this branch has not
    edited, and the gate's own rerun failed all three with
    `KeyError: 'asset_generation/web/backend/tests/'` while they passed when run
    by hand. A test that cannot certify its own change is not proof of it.

    The pattern, not the one site: every profile assertion in this module must
    survive `repo_root` pointing somewhere else.
    """
    _orchestration_as_main_has_it(tmp_path)

    with patch.object(settings, "repo_root", tmp_path):
        test_blobert_reruns_a_criterions_python_tests_through_its_asset_environment()
        test_the_backend_prefix_is_last_and_overlaps_neither_existing_blobert_prefix()
        test_no_profile_has_two_identical_criterion_test_commands()
        test_loregarden_reruns_a_criterions_jest_tests_through_the_client_runner()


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
