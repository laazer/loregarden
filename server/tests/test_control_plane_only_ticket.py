"""A ticket whose deliverable is control-plane state, not the tree, from verify to its gate.

lg-code-knowledge-2653. lg-code-knowledge-2647 was closed by hand because an
empty-by-design branch read as "the implementer produced nothing": the readiness
check refused verify, review and gate, and no message on the route described a
ticket whose deliverable is a design-artifact revision, a ticket edit or a
workflow-template change.

Criterion 1 (AC1 + AC3) is the chain itself, and it is asserted here against
**unmodified** code on purpose: the plan and spec stages both concluded the
chain is already open at HEAD once `no_diff_reason` is declared, and if any step
still refuses, the test that names it is this one rather than a later guess.

Two of these tests exist only to stop the chain passing for the wrong reason:

- `test_the_same_branch_without_the_declaration_is_refused_at_every_judge_stage`
  — readiness returns "nothing missing" for an *unreadable* worktree too
  (`_diff_missing` treats unknown as no-block), so a pass proves nothing unless
  its undeclared twin, in the same real repository, is refused.
- `test_a_criterion_settled_against_an_artifact_with_no_commit_sha_is_a_gap`
  — `criterion_check._evidence_current` needs a non-empty `commit_sha`, so the
  fixture stamping one is load-bearing. Without this test, a fixture that
  stopped stamping it would turn the criteria-gate assertion into a test of
  nothing.

R6 and R7 live here rather than with their own modules because both are the
*agent-facing* half of this same route — the tool documentation the remedy sends
an agent to, and the prompt block a judge stage reads in place of a diff — and
the ticket's unit is the route, not the file.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.db.versions.product_tdd_template import STAGES as PRODUCT_TDD_STAGES
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    CriterionDisposition,
    CriterionSettlement,
    MemoryBriefingAssembly,
    RunStatus,
    StageInput,
    StageStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
    Worktree,
)
from loregarden.models.domain.path_claim_enums import ClaimOutcome
from loregarden.models.domain.stage_types import StageType
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.criterion_check import check_criteria
from loregarden.services.criterion_gate import before_next_stage
from loregarden.services.criterion_gate_stages import check_due, gate_of
from loregarden.services.gates.gate_approvals import gate_would_skip_work
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import ObsidianMemoryStore
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.overlap_order_invariant import (
    remove_unfounded_overlap_orders,
    unfounded_overlap_orders,
)
from loregarden.services.path_claims import sibling_overlaps, ticket_claims
from loregarden.services.seed import seed_database
from loregarden.services.sibling_overlap_order import ORDER_CREATED_BY
from loregarden.services.stages.stage_readiness import missing_inputs
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from loregarden.services.workspace_paths import resolve_agent_context_dir
from sqlmodel import Session, select
from tests.factories import make_orchestration_run, make_ticket, make_workspace_ticket

#: The criterion a control-plane-only ticket settles against an artifact revision.
CRITERION = "The revised workflow template is the one the artifact names"

#: What the ticket declares instead of a diff.
DECLARATION = (
    "The deliverable is control-plane state in this repository: a workflow-template "
    "revision. Nothing in the tree changes."
)

#: A file a sibling's plan names, for the ordering tests at the end.
PLANNED_FILE = "server/loregarden/services/land_ticket.py"

#: The judge stages that declare `diff` as a required input, in order.
JUDGE_STAGES = ("verify", "review", "gate")

#: The V3 spine's shape, with the gate the live product-TDD template carries.
SHAPE = [
    {"key": "implement", "name": "Implement", "agent_id": "backend_implementer", "order": 1},
    {
        "key": "verify",
        "name": "Verify",
        "agent_id": "verifier",
        "order": 2,
        "stage_type": "verify",
        "required_inputs": ["diff", "acceptance_criteria"],
    },
    {
        "key": "review",
        "name": "Review",
        "order": 3,
        "stage_type": "parallel",
        "parallel_agents": [{"agent_id": "architecture_reviewer"}],
        "required_inputs": ["diff"],
    },
    {
        "key": "gate",
        "name": "Quality Gate",
        "order": 4,
        "stage_type": "gate",
        "agent_id": "gatekeeper",
        "required_inputs": ["diff", "acceptance_criteria"],
        "exit_actions_enabled": True,
        "exit_actions": [
            {
                "key": "operator-sign-off",
                "label": "Approve Quality Gate completion",
                "requirement": {
                    "kind": "operator_judgment",
                    "decision_prompt": "Approve completion of stage 'Quality Gate'.",
                },
            }
        ],
    },
    {"key": "done", "name": "Done", "order": 5, "agent_id": "", "terminal": True},
]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo)},
    ).stdout.strip()


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    """A checkout on a ticket branch cut from `main`, with no change of its own, ever.

    In its own directory: the test database lives in `tmp_path` and would read
    as an untracked change.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "checkout", "-q", "-b", "ticket")
    return repo


def _workspace_on(session: Session, repo: Path) -> Workspace:
    seed_database(session)
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    template = WorkflowTemplate(
        slug="cp-only", name="Control plane only", stages_json=json.dumps(SHAPE)
    )
    session.add(template)
    session.flush()
    workspace.workflow_template_id = template.id
    workspace.repo_path = str(repo)
    session.add(workspace)
    session.commit()
    return workspace


def _bind_worktree(session: Session, ticket: Ticket, repo: Path) -> None:
    """The ticket's tree, as a real row: `main` is the parent its diff is read against.

    Without the row, `resolve_ticket_checkout` falls back to the workspace root
    with no parent branch, and readiness answers "unknown" — which does not
    block either, and would pass every assertion below for the wrong reason.
    """
    run = AgentRun(
        run_code="run-cp-implement",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.SUCCEEDED,
    )
    session.add(run)
    session.commit()
    session.add(
        Worktree(
            workspace_id=ticket.workspace_id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            parent_branch="main",
            worktree_path=str(repo),
        )
    )
    session.commit()


def _settle(session: Session, ticket: Ticket, *, commit_sha: str) -> Artifact:
    artifact = Artifact(
        ticket_id=ticket.id,
        kind="design",
        title="Revised workflow template",
        content_json="{}",
        commit_sha=commit_sha,
    )
    session.add(artifact)
    session.commit()
    session.add(
        CriterionSettlement(
            ticket_id=ticket.id,
            criterion=CRITERION,
            disposition=CriterionDisposition.MET,
            evidence_artifact_id=artifact.id,
            commit_sha=commit_sha,
        )
    )
    session.commit()
    return artifact


def _at(session: Session, ticket: Ticket, key: str, status: StageStatus) -> None:
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, key, status)
    session.add_all([ticket, instance])
    session.commit()


def _stage(session: Session, ticket: Ticket, key: str) -> WorkflowStageDef:
    _, stages = resolve_ticket_stages(session, ticket)
    return next(stage for stage in stages if stage.key == key)


def _ticket_on(
    session: Session, repo: Path, external_id: str, *, declared: bool, sha: str | None
) -> Ticket:
    ticket = make_workspace_ticket(session, external_id)
    ticket.acceptance_criteria_json = serialize_criteria([CRITERION])
    if declared:
        ticket.no_diff_reason = DECLARATION
    session.add(ticket)
    session.commit()
    OrchestrationService(session).ensure_workflow_instance(ticket, commit=True)
    _bind_worktree(session, ticket, repo)
    if sha is not None:
        _settle(session, ticket, commit_sha=sha)
    _at(session, ticket, "implement", StageStatus.DONE)
    return ticket


@pytest.fixture(name="declared")
def declared_fixture(db_session: Session, repo: Path) -> Ticket:
    """The ticket this ticket is about: control-plane deliverable, criteria settled.

    `no_diff_reason` declared, its one criterion settled MET against an artifact
    stamped with the branch's HEAD, and not one change on the branch.
    """
    _workspace_on(db_session, repo)
    head = _git(repo, "rev-parse", "HEAD")
    return _ticket_on(db_session, repo, "cp-declared", declared=True, sha=head)


@pytest.fixture(name="undeclared")
def undeclared_fixture(db_session: Session, repo: Path) -> Ticket:
    """The same empty branch with nothing declared: the 2647 shape."""
    _workspace_on(db_session, repo)
    head = _git(repo, "rev-parse", "HEAD")
    return _ticket_on(db_session, repo, "cp-undeclared", declared=False, sha=head)


# --- criterion 1 / AC1: the chain is open ---------------------------------


def test_readiness_passes_for_verify_review_and_gate(db_session, declared, repo):
    """AC1: every stage that declares `diff` runs for a declared empty branch."""
    for key in JUDGE_STAGES:
        stage = _stage(db_session, declared, key)
        assert missing_inputs(db_session, declared, stage) == [], key


def test_the_same_branch_without_the_declaration_is_refused_at_every_judge_stage(
    db_session, undeclared, repo
):
    """Mock honesty: the pass above must come from the declaration, not from a
    worktree readiness could not read. Same repository, same empty branch, no
    declaration — every judge stage is refused for its diff."""
    for key in JUDGE_STAGES:
        [missing] = missing_inputs(db_session, undeclared, _stage(db_session, undeclared, key))
        assert missing.input is StageInput.DIFF, key


def test_the_criteria_gate_passes_on_an_artifact_stamped_at_head(db_session, declared, repo):
    """AC3: the evidence a control-plane ticket offers is its settled ledger.

    An empty branch makes `git diff --quiet <sha> HEAD` succeed, so evidence
    captured at the artifact's commit is current and no criterion is a gap.
    """
    _at(db_session, declared, "verify", StageStatus.DONE)
    _at(db_session, declared, "review", StageStatus.DONE)
    check = check_criteria(db_session, declared)
    assert check.gaps == []
    assert check.passed
    run = make_orchestration_run(
        db_session, workspace_id=declared.workspace_id, ticket_id=declared.id, run_code="o-cp"
    )
    assert not before_next_stage(db_session, run, declared), "the gate must not be held"


def test_a_criterion_settled_against_an_artifact_with_no_commit_sha_is_a_gap(db_session, repo):
    """The trap the fixture above steps around, asserted so it cannot rot.

    `_evidence_current` returns False for an artifact carrying no sha, so a
    control-plane ticket's criteria never settle without one. If this stops
    being true, the fixture's stamping is no longer load-bearing and the
    criteria-gate assertion above has stopped proving anything.
    """
    _workspace_on(db_session, repo)
    ticket = _ticket_on(db_session, repo, "cp-unstamped", declared=True, sha="")
    [gap] = check_criteria(db_session, ticket).gaps
    assert gap.criterion == CRITERION


def test_the_gate_clears_once_a_gatekeeper_run_has_succeeded(db_session, declared):
    """AC1: the honest route is non-manual — the gatekeeper is dispatched like
    any other agent (readiness no longer refuses it), its run succeeds, and the
    gate's own sign-off is then an ordinary post-work approval."""
    gate = _stage(db_session, declared, "gate")
    db_session.add(
        AgentRun(
            run_code="run-cp-gate",
            ticket_id=declared.id,
            workspace_id=declared.workspace_id,
            agent_id="gatekeeper",
            stage_key="gate",
            status=RunStatus.SUCCEEDED,
        )
    )
    db_session.commit()
    assert gate_would_skip_work(db_session, declared, gate) == ""


def test_a_settled_ledger_alone_does_not_satisfy_the_gate(db_session, declared):
    """Out of scope, pinned so it is not quietly implemented: the ledger is
    agent-writable, so waiving the gate on it would let the agent that declared
    `no_diff_reason` sign off its own gate. The deleted triage repro
    (548f8d57c) asked for exactly that."""
    gate = _stage(db_session, declared, "gate")
    assert check_criteria(db_session, declared).passed, "the ledger really is settled"
    refusal = gate_would_skip_work(db_session, declared, gate)
    assert "gate" in refusal
    assert "none has succeeded" in refusal


def test_the_ticket_reaches_its_gate_unlocked_and_with_nothing_ruled_out(db_session, declared):
    """AC1's "no hand-set state": nothing above pins the ticket's state, and no
    required stage was ruled out to get here.

    The gate's own `operator_judgment` exit action is a normal post-work
    sign-off, not a hand-set state — assumption 1 of the spec, pinned against
    the live template rather than this file's SHAPE so a change to the shipped
    workflow is visible here.
    """
    _at(db_session, declared, "verify", StageStatus.DONE)
    _at(db_session, declared, "review", StageStatus.DONE)
    db_session.refresh(declared)
    instance = workflow_instance_for(db_session, declared.id)
    _, stages = resolve_ticket_stages(db_session, declared)
    stage_map = parse_stage_map(instance, stages)

    assert not declared.state_locked
    assert declared.state is TicketState.IN_PROGRESS
    assert [key for key, status in stage_map.items() if status is StageStatus.WONT_DO] == []
    assert check_due(stages, stage_map, _stage(db_session, declared, "gate"))

    live_gate = next(stage for stage in PRODUCT_TDD_STAGES if stage["key"] == "gate")
    assert live_gate["stage_type"] == StageType.GATE.value
    kinds = [action["requirement"]["kind"] for action in live_gate["exit_actions"]]
    assert kinds == ["operator_judgment"]
    assert gate_of(stages).key == "gate"


# --- R6: the tool documentation the remedy sends an agent to --------------


def _no_diff_reason_description() -> str:
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    for tool in TOOL_DEFINITIONS:
        if tool["name"] == "loregarden_update_ticket":
            return tool["inputSchema"]["properties"]["no_diff_reason"]["description"]
    raise AssertionError("loregarden_update_ticket is not defined")


def test_the_no_diff_reason_argument_names_control_plane_state_beside_another_repository():
    """Criterion 11 / R6. The readiness remedy tells an agent to run
    `loregarden_update_ticket no_diff_reason=<why>`; a tool whose own schema
    says only "another repository" re-creates the mis-framing one hop later.

    Asserted on the rendered schema, because that is what reaches the agent —
    a docstring edit that does not reach the schema fixes nothing.
    """
    description = _no_diff_reason_description()
    assert re.search(r"control[- ]plane", description, re.IGNORECASE), description
    assert "another repository" in description, description


# --- R7: what a judge stage reads in place of a diff ----------------------


def _prompt_for(session: Session, ticket: Ticket, workspace: Workspace, run: AgentRun) -> str:
    executor = CliAgentExecutor(session)
    return executor._build_prompt(
        ticket,
        run,
        {"role_file": "agents/9_static_qa/static_qa_v1.md"},
        resolve_agent_context_dir(workspace),
        workspace,
        executor._resolve_stage_def(ticket, run),
        assembly_source=MemoryBriefingAssembly.DISPATCH,
    )


def _section(prompt: str, title: str) -> list[str]:
    lines = prompt.splitlines()
    assert title in lines, f"{title} is not in the prompt"
    start = lines.index(title) + 1
    body: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        body.append(line)
    return body


@pytest.fixture(name="two_prompts")
def two_prompts_fixture(db_session: Session, tmp_path: Path, repo: Path) -> tuple[str, str]:
    """The same ticket's prompt with and without its declaration, from one run.

    One ticket and one run, rendered twice, because any other pair differs in
    its ids and titles too and the diff below would then be noise rather than
    the declaration.
    """
    workspace = _workspace_on(db_session, repo)
    head = _git(repo, "rev-parse", "HEAD")
    ticket = _ticket_on(db_session, repo, "cp-prompt", declared=True, sha=head)
    run = AgentRun(
        run_code="run-cp-prompt",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="static_qa",
        skill_name="",
        stage_key="review",
    )
    db_session.add(run)
    db_session.commit()
    memory = AgentMemoryService(obsidian=ObsidianMemoryStore(tmp_path), graph_sqlite_base=None)
    with (
        patch("loregarden.agents.executors.cli.resolve_ticket_root", return_value=repo),
        patch.object(AgentMemoryService, "from_settings", return_value=memory),
    ):
        declared_prompt = _prompt_for(db_session, ticket, workspace, run)
        ticket.no_diff_reason = ""
        db_session.add(ticket)
        db_session.commit()
        ordinary_prompt = _prompt_for(db_session, ticket, workspace, run)
    return declared_prompt, ordinary_prompt


def test_the_no_diff_block_states_the_evidence_a_judge_reads_instead(two_prompts):
    """Criterion 8 / R7 (content, not wording): after the ticket's declaration,
    the block names what a judge stage reads in place of a diff — the settled
    criteria ledger and the artifact revisions its criteria name."""
    declared_prompt, _ = two_prompts
    body = "\n".join(_section(declared_prompt, "## No diff by design"))
    assert DECLARATION.split(".")[0] in body
    assert re.search(r"criteri", body, re.IGNORECASE), body
    assert re.search(r"artifact", body, re.IGNORECASE), body


def test_an_ordinary_ticket_sees_none_of_it(two_prompts):
    """`titled_block` renders nothing for an empty body, so the sentence has to
    ride inside the body passed with `ticket.no_diff_reason` rather than as a
    block of its own — otherwise every ordinary ticket reads it.

    Asserted without pinning the implementer's wording: every line the
    declaration adds to the prompt must sit inside the one block.
    """
    declared_prompt, ordinary_prompt = two_prompts
    assert "## No diff by design" not in ordinary_prompt
    section = set(_section(declared_prompt, "## No diff by design"))
    ordinary_lines = set(ordinary_prompt.splitlines())
    added = [
        line for line in declared_prompt.splitlines() if line.strip() and line not in ordinary_lines
    ]
    stray = [line for line in added if line not in section and line != "## No diff by design"]
    assert stray == [], f"these reach a ticket with no declaration: {stray}"


# --- R10's two readers: keyed on the field, not on its wording -------------
#
# Weakness this section exposes. R10 (the scope round's amendment) adds the two
# *readers* of `Ticket.no_diff_reason` whose comments teach the narrow theory —
# `path_claims._planned_paths` ("changes nothing in this repository … names
# files elsewhere") and `overlap_order_invariant`'s module docstring. The
# criterion says their behaviour does not change: a ticket with ANY
# `no_diff_reason` still contributes no planned path and still has its stale
# ordering edge removed.
#
# Nothing in the suite held that. Every `no_diff_reason` fixture in
# `test_path_claims.py` and `test_sibling_overlap_order.py` spells the reason
# "The deliverable is another repository", so the smallest wrong edit an
# implementer rewriting those comments can make — reading the *prose* rather
# than the field, `if "another repository" in ticket.no_diff_reason` — passes
# both of those files whole. These two tests fail under exactly that mutant and
# pass at HEAD. They live here rather than in those two files so that
# criterion 12's "both pass unchanged" stays literally checkable.


@pytest.fixture(name="order_siblings")
def order_siblings_fixture(db_session: Session) -> tuple[Ticket, Ticket]:
    """Two in-flight siblings under one milestone; the second is this ticket's shape."""
    seeded = db_session.exec(select(Ticket)).first()
    milestone = make_ticket(
        db_session,
        workspace_id=seeded.workspace_id,
        external_id="ms-cp-order",
        work_item_type=WorkItemType.MILESTONE,
    )
    first, second = (
        make_ticket(
            db_session,
            workspace_id=seeded.workspace_id,
            external_id=f"cp-order-{n}",
            parent_ticket_id=milestone.id,
            state=TicketState.IN_PROGRESS,
        )
        for n in (1, 2)
    )
    second.no_diff_reason = DECLARATION
    db_session.add(second)
    db_session.commit()
    return first, second


def _plan_of(session: Session, ticket: Ticket, files: list[str]) -> None:
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.PLAN,
        title="Plan",
        content={
            "approach": "x",
            "modules_touched": files,
            "premises_checked": [{"claim": "x", "checked": "x.py:1", "holds": True}],
        },
    )


def test_a_control_plane_declaration_claims_no_planned_path_either(db_session, order_siblings):
    """R10 / criterion 12. `_planned_paths` keys on the field being set, not on
    the reason naming another repository: a control-plane declaration — whose
    deliverable *is* in this repository — claims nothing its plan named, so
    neither sibling is ordered behind the other."""
    first, second = order_siblings
    assert "another repository" not in DECLARATION  # the mutant's hook, absent on purpose
    _plan_of(db_session, first, [PLANNED_FILE])
    _plan_of(db_session, second, ["server/loregarden/ — UNTOUCHED"])

    # A declared non-write is EMPTY, not UNAVAILABLE: the ticket claims nothing
    # here because it said so, which is an answer and not a failed read
    # (lg-code-knowledge-1342, spec d06b6aa6 R2.4).
    assert ticket_claims(db_session, second).claims == {}
    assert ticket_claims(db_session, second).outcome is ClaimOutcome.EMPTY
    assert sibling_overlaps(db_session, second).overlaps == ()
    assert sibling_overlaps(db_session, first).overlaps == ()


def test_a_stale_ordering_edge_is_removed_for_a_control_plane_declaration_too(
    db_session, order_siblings
):
    """R10 / criterion 12. The same for the invariant: an edge linked from a plan
    before the guard landed is unfounded whichever of the two cases the
    declaration names."""
    first, second = order_siblings
    _plan_of(db_session, first, [PLANNED_FILE])
    # The 887 shape: the edge only ever existed because this prose was read as a
    # claim on every file beneath it, so the overlap stands unless the guard holds.
    _plan_of(db_session, second, ["server/loregarden/ — UNTOUCHED"])
    TicketDependencyService(db_session).add_dependency(
        second.id, first.id, created_by=ORDER_CREATED_BY
    )

    [violation] = unfounded_overlap_orders(db_session)
    assert violation.ticket_id == second.id
    assert remove_unfounded_overlap_orders(db_session, [violation]) == 1
    assert db_session.exec(select(TicketDependency)).all() == []
