"""Every gate and review lane has an honest pass in every state it can see.

lg-tickets-reach-2985. Two tickets fixed one instance each of the same defect: a
gate with a ticket state in which no outcome passes. The visual lane, on a
workspace missing its declarations, could only record `not_captured`, which was
sent back for rework until the loop cap paused the ticket
(lg-tickets-reach-2970). A transition gate that could not run was handed to the
stage's agent to "fix" (lg-machine-resource-2112, lg-tickets-reach-2977). Per
CLAUDE.md, "a defect family is not a ticket": this module is the invariant,
generated over the state space instead of one fix per instance.

**The property.** For every judged unit and every state the unit can be in,
some honest action ends in an outcome that either PASSES or HOLDS (the stage
waits for a person or a retry: not applicable, environment fault, harness)
without a rework reroute. "Honest" is the important word: a captured visual
verdict on a workspace with nothing to launch is not an action the lane can
take, so it does not count as a way out.

**What is enumerated, and from where.** Nothing here names a lane or a gate:

- review lanes: every member of every PARALLEL stage of every workflow template
  in the database (`workflow_templates.stages_json`, the live source of truth);
- gate stages: every GATE stage of those templates (`is_gate_stage`);
- transition gates: every gate command of every orchestration profile
  (`list_profiles`), plus any stage's own `gate_commands`.

A lane, gate stage, profile or command added anywhere is checked by this module
on its next run, with no edit here (`test_a_new_lane_gate_stage_and_gate_command_
are_picked_up`).

**The states.** A unit is judged in every combination of the axes it could
read, whether or not today's code reads them, so a unit that starts reading one
is already covered:

- surface: the design output names a user-facing surface, or says none;
- declarations: every subset of the workspace files a visual review reads;
- runnable: the lane runs, the instance it would drive will not start, or the
  lane's own run dies of infrastructure;
- an operator question holding the gate, or none.

For a transition gate: it runs clean, its command is not on PATH, it reports
itself unavailable (EX_UNAVAILABLE), it hangs past its timeout twice, or the
machine has no capacity for it.

**Known open states** are listed in `KNOWN_OPEN` with the ticket that owns each,
and reproduced in `test_open_defect_repros.py` with a strict xfail. The
conformance asserts the violations found are exactly that list: a new one fails
here, and one that gets fixed fails here too, saying to close its ticket.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import shlex
import subprocess
import textwrap
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from unittest import mock
from uuid import uuid4

import pytest
from lore_eden.instances.ports import NoFreePortError
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.config import settings
from loregarden.core.workflow_loader import get_template_stages
from loregarden.mcp import local_instance_tools
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    GateOutcome,
    OrchestrationRun,
    ParallelAgentSpec,
    RunStatus,
    StageReportStatus,
    StageStatus,
    StageType,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services import parallel_stage
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.gates import gate_runner
from loregarden.services.gates.gate_capacity import GateCapacityUnavailable
from loregarden.services.gates.gate_recovery import GateDecision
from loregarden.services.gates.gate_runner import GATE_EX_UNAVAILABLE, run_transition_gates
from loregarden.services.operator_questions import ask_operator, is_gate_stage
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_profile import OrchestrationProfile, list_profiles
from loregarden.services.review_config import CONFIG_FILE
from loregarden.services.rework_feedback import rework_reroute_count
from loregarden.services.stages.stage_report import parse_stage_report
from loregarden.services.stages.stage_retry_budget import count_gate_fix_attempts
from loregarden.services.stages.stage_transient_retry import transient_failure_reason
from loregarden.services.stages.stage_verdict import (
    collect_signals,
    derive_verdict,
    handoff_expected_for,
)
from loregarden.services.studio_routing import is_parallel_stage
from loregarden.services.visual_qa_result import FidelityClaim, VisualQaOutcome
from loregarden.services.workflow_state import initial_stages_json
from loregarden.services.workspace_instance_templates import TEMPLATE_FILE
from sqlmodel import Session, select
from tests.factories import make_agent_run
from tests.test_operator_questions import _request
from tests.test_visual_qa_result_record import _payload, capture_ids_cited, store_captures

# ---- the state space ---------------------------------------------------------------


class Surface(StrEnum):
    NAMED = "named"
    NONE = "none"


class Runnable(StrEnum):
    RUNS = "runs"
    #: Declared, but the instance the lane would drive does not come up.
    INSTANCE_WONT_START = "instance_wont_start"
    #: The lane's own run dies of infrastructure (an overloaded API).
    LANE_CANNOT_RUN = "lane_cannot_run"


class Question(StrEnum):
    OPEN = "open"
    NONE = "none"


#: Every workspace file a visual review reads, each with content that declares it.
#: Only the instance is owed (`workspace_declarations`); the Review page's runner
#: stays an axis so the property proves its absence changes nothing.
DECLARATIONS: dict[Path, str] = {
    TEMPLATE_FILE: textwrap.dedent(
        """
        version: 1
        templates:
          - name: web
            kind: server
            command: ["python3", "-m", "http.server", "{port}"]
        """
    ),
    CONFIG_FILE: json.dumps({"launch": {"command": ["npm", "run", "dev"]}}),
}


@dataclass(frozen=True)
class LaneState:
    surface: Surface
    declared: frozenset[Path]
    runnable: Runnable
    question: Question

    @property
    def capturable(self) -> bool:
        """Whether a browser review could actually look at the instance."""
        return TEMPLATE_FILE in self.declared and self.runnable is Runnable.RUNS

    @property
    def missing(self) -> list[str]:
        """What the lane would honestly name as missing, were it not capturable."""
        if TEMPLATE_FILE not in self.declared:
            return [str(TEMPLATE_FILE)]
        return ["the declared instance did not start"]

    def label(self) -> str:
        declared = ",".join(sorted(path.name for path in self.declared)) or "nothing"
        return (
            f"surface={self.surface.value} declared={declared} "
            f"runnable={self.runnable.value} question={self.question.value}"
        )


def lane_states() -> list[LaneState]:
    subsets = [
        frozenset(combo)
        for size in range(len(DECLARATIONS) + 1)
        for combo in itertools.combinations(DECLARATIONS, size)
    ]
    return [
        LaneState(surface, declared, runnable, question)
        for surface, declared, runnable, question in itertools.product(
            Surface, subsets, Runnable, Question
        )
    ]


class Outcome(StrEnum):
    PASS = "pass"
    #: Waits for a person or a retry, with no rework round charged.
    HELD = "held"
    REWORK = "rework"


class Record(StrEnum):
    CAPTURED = "captured"
    NOT_CAPTURED = "not_captured"


@dataclass(frozen=True)
class Action:
    """One thing a lane can honestly do in a state, and what it records first."""

    name: str
    record: Record | None = None
    dies: bool = False


def honest_actions(state: LaneState) -> list[Action]:
    """What a lane can truthfully do in ``state``. A self-declared block is not one.

    A lane that reports `blocked` is making a claim the server cannot check, and
    the property is about states the server itself can recognise. So the actions
    are: run and pass, or record the one visual result that is true here and
    pass. A captured verdict needs something to capture and a surface whose copy
    the design decided; a non-capture is true only where nothing could be launched.
    """
    if state.runnable is Runnable.LANE_CANNOT_RUN:
        return [Action("the run dies of infrastructure", dies=True)]
    actions = [Action("report pass")]
    if not state.capturable:
        actions.append(Action("record not_captured, report pass", record=Record.NOT_CAPTURED))
    elif state.surface is Surface.NAMED:
        actions.append(Action("record the capture, report pass", record=Record.CAPTURED))
    return actions


# ---- the judged units ----------------------------------------------------------------


@dataclass(frozen=True)
class JudgedUnit:
    """One agent judged at one stage of one template."""

    template_id: str
    template_slug: str
    stages: tuple[WorkflowStageDef, ...]
    stage: WorkflowStageDef
    agent_id: str

    @property
    def parallel(self) -> bool:
        return is_parallel_stage(self.stage)

    def label(self) -> str:
        return f"{self.template_slug}:{self.stage.key}:{self.agent_id}"


def judged_units(session: Session) -> list[JudgedUnit]:
    """Every review lane and gate stage, read from the database's templates."""
    units: list[JudgedUnit] = []
    for template in session.exec(select(WorkflowTemplate).order_by(WorkflowTemplate.slug)).all():
        stages = tuple(get_template_stages(template))
        for stage in stages:
            if is_parallel_stage(stage):
                agents = [spec.agent_id for spec in stage.parallel_agents]
            elif is_gate_stage(stage):
                agents = [stage.agent_id]
            else:
                continue
            units.extend(
                JudgedUnit(template.id, template.slug, stages, stage, agent_id)
                for agent_id in agents
                if agent_id
            )
    return units


# ---- one case: a fresh workspace and ticket in one state --------------------------------

INFRASTRUCTURE_STDERR = "API Error: 529 overloaded"


def _stage_report(status: StageReportStatus) -> str:
    payload = {"status": status.value, "confidence": 0.9}
    return f"<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(payload)}\n<<<END_STAGE_REPORT>>>\n"


@dataclass
class CaseFactory:
    """Builds a workspace and a ticket at ``unit``'s stage, in ``state``."""

    session: Session
    root: Path
    made: int = field(default=0)

    def ticket(self, unit: JudgedUnit, state: LaneState) -> Ticket:
        self.made += 1
        slug = f"hp{uuid4().hex[:10]}"
        repo = self.root / slug
        (repo / ".loregarden").mkdir(parents=True)
        for path in state.declared:
            (repo / path).write_text(DECLARATIONS[path], encoding="utf-8")
        workspace = Workspace(
            slug=slug, name=slug, repo_path=str(repo), workflow_template_id=unit.template_id
        )
        self.session.add(workspace)
        self.session.commit()
        ticket = Ticket(
            external_id=f"{slug}-1",
            workspace_id=workspace.id,
            title="Honest-pass conformance case",
            state=TicketState.IN_PROGRESS,
            workflow_stage_key=unit.stage.key,
            workflow_stage_status=StageStatus.RUNNING,
        )
        self.session.add(ticket)
        self.session.commit()
        self.session.refresh(ticket)
        self.session.add(
            WorkflowInstance(
                ticket_id=ticket.id,
                template_id=unit.template_id,
                current_stage_key=unit.stage.key,
                stages_json=initial_stages_json(list(unit.stages)),
            )
        )
        self.session.commit()
        if state.surface is Surface.NONE:
            execute_tool(
                self.session,
                "loregarden_record_ux_answers",
                {
                    "ticket_id": ticket.external_id,
                    "no_change_reason": "Conformance case: nothing a person can see changes",
                },
            )
        if state.question is Question.OPEN:
            ask_operator(self.session, ticket, _request(stage_key=unit.stage.key))
        if state.runnable is Runnable.INSTANCE_WONT_START:
            self._visual_lane_launch_refused(ticket, unit)
        return ticket

    def _visual_lane_launch_refused(self, ticket: Ticket, unit: JudgedUnit) -> None:
        """The world in which the instance will not start: the visual lane's launch,
        through the real launch tool, refused by the machine (lg-tickets-reach-2993)."""
        run = make_agent_run(
            self.session,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            run_code=f"hp-launch-{uuid4().hex[:8]}",
            agent_id=VISUAL_QA_AGENT_ID,
            stage_key=unit.stage.key,
        )
        manager = mock.Mock()
        manager.launch.side_effect = NoFreePortError("no free port in 8300-8999")
        with mock.patch.object(local_instance_tools, "get_instance_manager", return_value=manager):
            local_instance_tools.launch_for_run(
                self.session, None, {"template": "web"}, orchestrated=True, run_id=run.id
            )

    def record(self, ticket: Ticket, record: Record, state: LaneState) -> None:
        workspace = self.session.get(Workspace, ticket.workspace_id)
        if record is Record.CAPTURED:
            payload = _payload(
                workspace_slug=workspace.slug, instance_template=f"{workspace.slug}/web"
            )
        else:
            payload = _payload(
                workspace_slug=workspace.slug,
                outcome=VisualQaOutcome.NOT_CAPTURED,
                not_captured={"workspace_slug": workspace.slug, "missing": state.missing},
                instance_template="",
                reference=None,
                implementation=None,
                fidelity=FidelityClaim.NOT_CLAIMED,
                compared_regions=[],
                viewports=[],
                evidence_capture_ids=[],
                baseline=None,
                severities=[],
            )
        payload["ticket_id"] = ticket.external_id
        # A captured verdict's ids are opened by the lane's evidence hold
        # (lg-carry-product-2946), so the honest pass stores what it cites.
        store_captures(ticket.id, *capture_ids_cited(payload))
        execute_tool(self.session, "loregarden_record_visual_qa_result", payload)


def _lane_outcome(result: parallel_stage.ParallelMemberResult) -> Outcome:
    """How `parallel_stage._route_parallel_stage_failures` treats one member.

    A member with no failure passes. An environment fault, a transient failure
    and a usage limit all hold the stage without a reroute
    (`_hold_without_rework` and the transient branch). Anything else is rework.
    """
    if not result.failure:
        return Outcome.PASS
    if result.environment_fault or result.transient or result.usage_limit is not None:
        return Outcome.HELD
    return Outcome.REWORK


def _single_stage_outcome(
    session: Session, ticket: Ticket, unit: JudgedUnit, action: Action
) -> Outcome:
    """How a single-agent stage's completion treats the run.

    A run that died is classified as `stage_transient_retry` classifies it; a
    passing claim is derived as `complete_stage` derives it, where BLOCKED
    blocks for whoever can clear it and never routes back.
    """
    if action.dies:
        reason = transient_failure_reason(RunStatus.FAILED, stdout="", stderr=INFRASTRUCTURE_STDERR)
        return Outcome.HELD if reason else Outcome.REWORK
    verdict = derive_verdict(
        collect_signals(
            session,
            ticket,
            report=parse_stage_report(_stage_report(StageReportStatus.PASS)),
            tool_outcome=StageReportStatus.PASS,
            stage_def=unit.stage,
            handoff_expected=handoff_expected_for(unit.stage),
            agent_id=unit.agent_id,
        )
    )
    if verdict.status is StageReportStatus.PASS:
        return Outcome.PASS
    if verdict.status is StageReportStatus.BLOCKED:
        return Outcome.HELD
    return Outcome.REWORK


def judge(factory: CaseFactory, unit: JudgedUnit, state: LaneState, action: Action) -> Outcome:
    """Build the case, take ``action`` in it, and judge the unit as the stage does."""
    ticket = factory.ticket(unit, state)
    if action.record is not None:
        factory.record(ticket, action.record, state)
    if not unit.parallel:
        return _single_stage_outcome(factory.session, ticket, unit, action)
    result = parallel_stage.member_result(
        unit.agent_id,
        status=RunStatus.FAILED if action.dies else RunStatus.SUCCEEDED,
        stdout="" if action.dies else _stage_report(StageReportStatus.PASS),
        stderr=INFRASTRUCTURE_STDERR if action.dies else "",
        session=factory.session,
        ticket=ticket,
        stage_def=unit.stage,
    )
    return _lane_outcome(result)


@dataclass(frozen=True)
class Violation:
    unit: str
    agent_id: str
    state: LaneState
    tried: tuple[str, ...]

    def describe(self) -> str:
        return f"{self.unit} [{self.state.label()}]: every honest action reworks ({self.tried})"


def lane_violations(
    factory: CaseFactory, units: list[JudgedUnit], states: list[LaneState] | None = None
) -> list[Violation]:
    """Each (unit, state) in which no honest action passes or holds."""
    found: list[Violation] = []
    for unit in units:
        for state in lane_states() if states is None else states:
            actions = honest_actions(state)
            if not any(
                judge(factory, unit, state, action) is not Outcome.REWORK for action in actions
            ):
                found.append(
                    Violation(unit.label(), unit.agent_id, state, tuple(a.name for a in actions))
                )
    return found


#: Open instances of the family, each owned by a ticket and reproduced in
#: `test_open_defect_repros.py`. A predicate over (agent, state).
KNOWN_OPEN: dict[str, Callable[[str, LaneState], bool]] = {}


def _known_open(violation: Violation) -> str:
    return next(
        (
            ticket
            for ticket, matches in KNOWN_OPEN.items()
            if matches(violation.agent_id, violation.state)
        ),
        "",
    )


@pytest.fixture(name="factory")
def factory_fixture(db_session: Session, tmp_path: Path) -> CaseFactory:
    return CaseFactory(db_session, tmp_path)


@pytest.fixture(name="units")
def units_fixture(db_session: Session) -> list[JudgedUnit]:
    units = judged_units(db_session)
    # A floor, so an enumeration that silently reads nothing cannot pass: the
    # seeded templates carry review lanes and gate stages, the visual lane among them.
    assert any(unit.parallel for unit in units), units
    assert any(not unit.parallel for unit in units), units
    assert VISUAL_QA_AGENT_ID in {unit.agent_id for unit in units}, units
    return units


# ---- the conformance: review lanes and gate stages ----------------------------------


#: The states are judged in shards so no one test passes the per-test ceiling
#: (`tests/slow_test_ceiling.py`): the whole space took 11s on a CI runner.
STATE_SHARDS = 8


@pytest.mark.parametrize("shard", range(STATE_SHARDS))
def test_every_lane_and_gate_stage_has_an_honest_pass_in_every_state(
    factory: CaseFactory, units: list[JudgedUnit], shard: int
):
    states = lane_states()[shard::STATE_SHARDS]
    violations = lane_violations(factory, units, states)

    unexpected = [v.describe() for v in violations if not _known_open(v)]
    assert not unexpected, "\n".join(unexpected)
    assert factory.made >= len(units) * len(states), "every state was built"


def test_the_shards_cover_every_state():
    shards = [lane_states()[shard::STATE_SHARDS] for shard in range(STATE_SHARDS)]
    assert sorted(len(s) for s in shards)[0] > 0
    assert sum(len(s) for s in shards) == len(lane_states())


def test_every_known_open_instance_still_reproduces(factory: CaseFactory, units: list[JudgedUnit]):
    """A fix lands anywhere, and this goes red so its ticket is closed."""
    agents = {unit.agent_id for unit in units}
    known = [
        state
        for state in lane_states()
        if any(matches(agent, state) for matches in KNOWN_OPEN.values() for agent in agents)
    ]
    still_open = {_known_open(v) for v in lane_violations(factory, units, known)}
    fixed = sorted(set(KNOWN_OPEN) - still_open)
    assert not fixed, (
        f"{fixed} no longer reproduce here: close the ticket, drop it from KNOWN_OPEN and "
        "from test_open_defect_repros.py"
    )


def test_the_check_sees_the_family_when_the_visual_fault_is_reverted(factory: CaseFactory, units):
    """AC2. The missing-declaration state is fixed on main (lg-tickets-reach-2970), so
    the conformance passes there; this proves it is because of the fix and not
    because the check cannot see the state. With `visual_qa_environment_fault`
    answering "" (the code before 2970), the visual lane's missing-declaration
    states have no honest pass, and the check names them.
    """
    visual = [unit for unit in units if unit.agent_id == VISUAL_QA_AGENT_ID]
    with (
        mock.patch.object(parallel_stage, "visual_qa_environment_fault", return_value=""),
        mock.patch(
            "loregarden.services.stages.stage_verdict.visual_qa_environment_fault", return_value=""
        ),
    ):
        violations = lane_violations(factory, visual)

    missing_declaration = [
        v
        for v in violations
        if v.state.surface is Surface.NAMED
        and TEMPLATE_FILE not in v.state.declared
        and v.state.runnable is not Runnable.LANE_CANNOT_RUN
    ]
    assert missing_declaration, [v.describe() for v in violations]
    assert {v.state.declared for v in missing_declaration} == {
        frozenset(),
        frozenset({CONFIG_FILE}),
    }


# ---- the conformance: transition gates -----------------------------------------------


class GateEnvironment(StrEnum):
    RUNS = "runs"
    NOT_ON_PATH = "not_on_path"
    REPORTS_UNAVAILABLE = "reports_unavailable"
    HANGS = "hangs"
    NO_CAPACITY = "no_capacity"


@dataclass(frozen=True)
class TransitionGate:
    source: str
    command: str

    def label(self) -> str:
        return f"{self.source}: {self.command}"


def transition_gates(session: Session) -> list[TransitionGate]:
    """Every gate command of every profile, and every stage's own gate commands."""
    anywhere = Workspace(slug="honest-pass-probe", name="probe", repo_path=".")
    gates = [
        TransitionGate(f"profile {profile.slug}", command)
        for profile in list_profiles(anywhere)
        if profile.gates.enabled
        for command in profile.gates.commands
        if command.strip()
    ]
    for template in session.exec(select(WorkflowTemplate).order_by(WorkflowTemplate.slug)).all():
        gates.extend(
            TransitionGate(f"stage {template.slug}:{stage.key}", command)
            for stage in get_template_stages(template)
            for command in stage.gate_commands
            if command.strip()
        )
    return gates


#: The real one, for the calls that are not the gate (the tree guard's `git status`):
#: `gate_runner.subprocess` is the process-wide module, so the patch reaches them too.
_REAL_RUN = subprocess.run


def _fake_process(
    environment: GateEnvironment, gate_argv: list[str]
) -> Callable[..., subprocess.CompletedProcess]:
    def run(argv, **kwargs):
        if list(argv) != gate_argv:
            return _REAL_RUN(argv, **kwargs)
        if environment is GateEnvironment.NOT_ON_PATH:
            raise FileNotFoundError(2, "No such file or directory", argv[0])
        if environment is GateEnvironment.HANGS:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout") or 1)
        code = GATE_EX_UNAVAILABLE if environment is GateEnvironment.REPORTS_UNAVAILABLE else 0
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="")

    return run


def gate_result(
    session: Session, gate: TransitionGate, environment: GateEnvironment, repo: Path
) -> gate_runner.GateRunResult:
    """What `run_transition_gates` makes of ``gate`` alone, run in ``environment``."""
    profile = OrchestrationProfile(slug="honest-pass")
    profile.gates.enabled = True
    profile.gates.commands = [gate.command]
    workspace = Workspace(slug="honest-pass-gate", name="gate", repo_path=str(repo))
    ticket = Ticket(id=f"hp-{uuid4().hex[:8]}", external_id="HP-1", workspace_id="ws", title="t")
    capacity = mock.patch.object(
        gate_runner,
        "acquire_gate_capacity",
        side_effect=GateCapacityUnavailable("no heavy host capacity (the line stopped moving)"),
    )
    context = gate_runner.build_gate_context(
        workspace=workspace, ticket=ticket, from_stage="a", to_stage="b", repo_root=repo
    )
    gate_argv = shlex.split(gate_runner.format_gate_command(gate.command, context))
    with (
        mock.patch.object(
            gate_runner.subprocess, "run", side_effect=_fake_process(environment, gate_argv)
        ),
        capacity if environment is GateEnvironment.NO_CAPACITY else contextlib.nullcontext(),
    ):
        return run_transition_gates(
            session, profile, workspace, ticket, from_stage="a", to_stage="b"
        )


def gate_decision_charges_rework(
    session: Session, factory: CaseFactory, unit: JudgedUnit, result: gate_runner.GateRunResult
) -> bool:
    """Whether recovery sends clean work back for ``result``: a reroute, or a round charged."""
    state = LaneState(Surface.NONE, frozenset(DECLARATIONS), Runnable.RUNS, Question.NONE)
    ticket = factory.ticket(unit, state)
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    stage_def = next(stage for stage in stages if stage.key == unit.stage.key)
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
    )
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)
    with mock.patch(
        "loregarden.services.gates.gate_recovery.run_transition_gates", return_value=result
    ):
        decision = BuiltinOrchestrator(session).gates.run_gates_with_autofix(
            ticket,
            OrchestrationProfile(slug="honest-pass"),
            stage_def,
            instance,
            stages,
            orch_run,
            from_stage=unit.stage.key,
            to_stage="next",
        )
    return (
        decision is GateDecision.REROUTED
        or count_gate_fix_attempts(session, ticket.id, unit.stage.key) > 0
        or rework_reroute_count(session, ticket, unit.stage.key) > 0
    )


def gate_violations(
    session: Session,
    factory: CaseFactory,
    gates: list[TransitionGate],
    unit: JudgedUnit,
    repo: Path,
    environments: tuple[GateEnvironment, ...] = tuple(GateEnvironment),
) -> list[str]:
    found: list[str] = []
    for gate in gates:
        for environment in environments:
            result = gate_result(session, gate, environment, repo)
            # Non-vacuous: the environment reached the runner as that environment.
            if result.ok is not (environment is GateEnvironment.RUNS):
                found.append(f"{gate.label()} [{environment.value}]: runner saw {result.outcome}")
            if gate_decision_charges_rework(session, factory, unit, result):
                found.append(
                    f"{gate.label()} [{environment.value}]: {result.outcome} reworks clean work"
                )
    return found


@pytest.fixture(name="gate_repo")
def gate_repo_fixture(tmp_path: Path) -> Path:
    repo = tmp_path / "gate-repo"
    repo.mkdir()
    return repo


@pytest.fixture(name="gate_unit")
def gate_unit_fixture(units: list[JudgedUnit]) -> JudgedUnit:
    """A single-agent stage a transition gate can follow; any template's will do."""
    return next(unit for unit in units if not unit.parallel)


@pytest.fixture(autouse=True)
def _no_capacity_ledger(monkeypatch):
    """The capacity line is its own state (`NO_CAPACITY`), patched where it is used."""
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)


@pytest.mark.parametrize("environment", list(GateEnvironment), ids=lambda e: e.name.lower())
def test_every_transition_gate_has_an_honest_pass_in_every_environment(
    db_session: Session,
    factory: CaseFactory,
    gate_unit: JudgedUnit,
    gate_repo: Path,
    environment: GateEnvironment,
):
    """One environment per test, so no one test passes the per-test ceiling."""
    gates = transition_gates(db_session)
    assert gates, "the profiles carry gate commands"

    violations = gate_violations(
        db_session, factory, gates, gate_unit, gate_repo, environments=(environment,)
    )

    assert not violations, "\n".join(violations)


def test_every_gate_outcome_that_found_nothing_holds_rather_than_reworks(
    db_session: Session, factory: CaseFactory, gate_unit: JudgedUnit
):
    """Every `GateOutcome` but FAILED (the one that names a finding), enumerated from
    the enum, so an outcome added there is judged here too."""
    for outcome in GateOutcome:
        if outcome is GateOutcome.FAILED:
            continue
        result = gate_runner.GateRunResult(
            ok=not outcome.reached_no_verdict, outcome=outcome, message=f"gate {outcome.value}"
        )
        assert not gate_decision_charges_rework(db_session, factory, gate_unit, result), outcome


def test_the_gate_check_sees_the_family_when_unrun_gates_are_handed_to_the_agent(
    db_session: Session, factory: CaseFactory, gate_unit: JudgedUnit, gate_repo: Path
):
    """The control for the gate half: with a gate that never ran treated as a
    finding (the code before lg-machine-resource-2112), the check names it."""
    gates = transition_gates(db_session)[:1]
    with mock.patch.object(
        GateOutcome, "reached_no_verdict", new_callable=mock.PropertyMock, return_value=False
    ):
        violations = gate_violations(db_session, factory, gates, gate_unit, gate_repo)

    assert violations
    assert all("[runs]" not in violation for violation in violations), violations


# ---- AC3: a new lane, gate stage or gate command is picked up --------------------------


@pytest.fixture(name="new_template")
def new_template_fixture(db_session: Session) -> Iterator[WorkflowTemplate]:
    stages = [
        WorkflowStageDef(
            key="implement", name="Implement", order=1, agent_id="backend_implementer"
        ),
        WorkflowStageDef(
            key="review",
            name="Review",
            order=2,
            stage_type=StageType.PARALLEL,
            agent_id="hypothetical_lane",
            parallel_agents=[ParallelAgentSpec(agent_id="hypothetical_lane")],
            gate_commands=["hypothetical-stage-gate --check"],
        ),
        WorkflowStageDef(
            key="signoff",
            name="Signoff",
            order=3,
            stage_type=StageType.GATE,
            agent_id="hypothetical_gatekeeper",
        ),
        WorkflowStageDef(key="done", name="Done", order=4, terminal=True),
    ]
    template = WorkflowTemplate(
        slug=f"hp-new-{uuid4().hex[:6]}",
        name="Hypothetical",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in stages]),
        transitions_json="[]",
    )
    db_session.add(template)
    db_session.commit()
    yield template


@pytest.fixture(name="new_profile_dir")
def new_profile_dir_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "orchestration"
    root.mkdir()
    (root / "hypothetical.yaml").write_text(
        "slug: hypothetical\ngates:\n  enabled: true\n  commands:\n    - hypothetical-gate --all\n",
        encoding="utf-8",
    )
    return root


def test_a_new_lane_gate_stage_and_gate_command_are_picked_up(
    db_session: Session, factory: CaseFactory, new_template: WorkflowTemplate, new_profile_dir
):
    units = [unit for unit in judged_units(db_session) if unit.template_id == new_template.id]
    assert {(unit.agent_id, unit.parallel) for unit in units} == {
        ("hypothetical_lane", True),
        ("hypothetical_gatekeeper", False),
    }
    # Judged like any other: a lane that reads nothing has its honest pass.
    assert lane_violations(factory, units) == []

    with mock.patch(
        "loregarden.services.orchestration_profile.orchestration_dir", return_value=new_profile_dir
    ):
        commands = {gate.command for gate in transition_gates(db_session)}
    assert {"hypothetical-gate --all", "hypothetical-stage-gate --check"} <= commands
