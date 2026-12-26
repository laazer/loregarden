"""`validate_stage_agent_ids` reads every place a stage names an agent, and
`validate_workflow_definition` is the single entry point for the full Studio
workflow validator set.
"""

from __future__ import annotations

import ast
import json
from unittest import mock

import pytest
from loregarden.models.domain import (
    ExitActionRequirementKind,
    StudioWorkflow,
    StudioWorkflowCreate,
    StudioWorkflowStage,
    StudioWorkflowUpdate,
    WorkflowExitAction,
)
from loregarden.models.domain.schemas import ClassifyRoute, ParallelAgentSpec
from loregarden.models.domain.schemas_exit_actions import RuntimeCapabilityRequirement
from loregarden.services import studio_workflow_validation
from loregarden.services.studio_service import StudioService
from loregarden.services.studio_workflow_validation import validate_stage_agent_ids
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT


def _stages() -> list[StudioWorkflowStage]:
    return [
        StudioWorkflowStage(key="plan", name="Plan", agent_id="lead"),
        StudioWorkflowStage(
            key="build",
            name="Build",
            classify_routes=[ClassifyRoute(agent_id="router-pick"), ClassifyRoute(agent_id="")],
        ),
        StudioWorkflowStage(
            key="review",
            name="Review",
            parallel_agents=[ParallelAgentSpec(agent_id="lane-a"), ParallelAgentSpec(agent_id="")],
        ),
        StudioWorkflowStage(key="gate", name="Gate", stage_type="gate"),
    ]


def _validate(available: list[str]) -> None:
    with mock.patch.object(
        studio_workflow_validation, "available_agent_ids", return_value=available
    ):
        validate_stage_agent_ids(mock.Mock(), _stages())


def test_every_named_agent_that_exists_passes() -> None:
    _validate(["lead", "router-pick", "lane-a"])


@pytest.mark.parametrize("missing", ["lead", "router-pick", "lane-a"])
def test_an_unknown_agent_is_refused_wherever_a_stage_names_it(missing: str) -> None:
    available = [agent for agent in ["lead", "router-pick", "lane-a"] if agent != missing]
    with pytest.raises(ValueError) as refused:
        _validate(available)
    assert str(refused.value).endswith(f": {missing}")


# ---------------------------------------------------------------------------
# AC9: validate_workflow_definition parity across create / update / publish
# ---------------------------------------------------------------------------

STUDIO_WORKFLOW_VALIDATORS: frozenset[str] = frozenset(
    {
        "validate_stage_agent_ids",
        "validate_stage_route_targets",
        "validate_classify_routes_are_selectable",
        "validate_has_terminal_stage",
        "validate_stage_skill_names",
        "validate_alternative_groups",
        "validate_agent_groups",
        "validate_against_catalog",
    }
)


def _valid_workflow_stages() -> list[StudioWorkflowStage]:
    return [
        StudioWorkflowStage(
            key="plan",
            name="Plan",
            order=0,
            agent_id="planner",
            # No skill_name: `available_skills()` reads the `skills` table, which
            # `isolated_db` does not seed, so any non-empty name here would make the
            # baseline itself invalid and mask the planted unknown_skill case below.
        ),
        StudioWorkflowStage(
            key="done",
            name="Done",
            order=1,
            agent_id="",
            terminal=True,
        ),
    ]


def _valid_workflow_transitions() -> list[dict[str, str]]:
    return [{"from": "plan", "to": "done", "when": ""}]


def _stages_with_violation(violation_kind: str) -> list[StudioWorkflowStage]:
    stages = _valid_workflow_stages()
    if violation_kind == "unknown_agent":
        stages[0].agent_id = "nonexistent-planted-agent"
    elif violation_kind == "unknown_skill":
        stages[0].skill_name = "nonexistent-planted-skill"
    elif violation_kind == "unknown_exit_action":
        # The model refuses exit_actions on a stage that has not enabled them,
        # and that refusal would fire before any validator saw the bad capability.
        stages[0].exit_actions_enabled = True
        stages[0].exit_actions = [
            WorkflowExitAction(
                key="planted-bad-action",
                label="Planted bad action",
                requirement=RuntimeCapabilityRequirement(
                    kind=ExitActionRequirementKind.RUNTIME_CAPABILITY,
                    capability_id="nonexistent_planted_capability",
                ),
            )
        ]
    else:
        raise AssertionError(f"Unexpected violation kind: {violation_kind}")
    return stages


@pytest.mark.parametrize(
    "violation_kind",
    ["unknown_agent", "unknown_skill", "unknown_exit_action"],
)
def test_validate_workflow_definition_parity_on_planted_violations(
    isolated_db,
    violation_kind: str,
) -> None:
    """AC9: validate_workflow_definition, create_workflow, update_workflow (stages),
    and publish_workflow all refuse each planted violation with the same ValueError.
    """
    from loregarden.services.studio_workflow_validation import validate_workflow_definition

    bad_stages = _stages_with_violation(violation_kind)
    transitions = _valid_workflow_transitions()
    # `create_workflow` stores `slugify(body.slug)`, which folds underscores to
    # hyphens; a slug built straight from violation_kind would be created under
    # one name and looked up under another.
    kind_slug = violation_kind.replace("_", "-")

    with Session(isolated_db) as session:
        with pytest.raises(ValueError) as direct_exc:
            validate_workflow_definition(session, bad_stages, transitions)
        expected_msg = str(direct_exc.value)
        assert expected_msg

        service = StudioService(session)

        with pytest.raises(ValueError) as create_exc:
            service.create_workflow(
                StudioWorkflowCreate(
                    slug=f"parity-create-{kind_slug}",
                    name="Parity Create",
                    stages=bad_stages,
                    transitions=transitions,
                )
            )
        assert str(create_exc.value) == expected_msg

        update_slug = f"parity-update-{kind_slug}"
        service.create_workflow(
            StudioWorkflowCreate(
                slug=update_slug,
                name="Parity Update",
                stages=_valid_workflow_stages(),
                transitions=transitions,
            )
        )
        with pytest.raises(ValueError) as update_exc:
            service.update_workflow(
                update_slug,
                StudioWorkflowUpdate(stages=bad_stages, transitions=transitions),
            )
        assert str(update_exc.value) == expected_msg

        publish_slug = f"parity-publish-{kind_slug}"
        session.add(
            StudioWorkflow(
                slug=publish_slug,
                name="Parity Publish",
                stages_json=json.dumps([s.model_dump() for s in bad_stages]),
                transitions_json=json.dumps(transitions),
                gate_commands_json="[]",
            )
        )
        session.commit()
        with pytest.raises(ValueError) as publish_exc:
            service.publish_workflow(publish_slug)
        assert str(publish_exc.value) == expected_msg


def test_validate_workflow_definition_and_studio_paths_accept_valid_workflow(isolated_db) -> None:
    """AC9 positive path: a valid workflow passes validate_workflow_definition,
    create_workflow, update_workflow, and publish_workflow.
    """
    from loregarden.services.studio_workflow_validation import validate_workflow_definition

    stages = _valid_workflow_stages()
    transitions = _valid_workflow_transitions()

    with Session(isolated_db) as session:
        validate_workflow_definition(session, stages, transitions)
        service = StudioService(session)
        created = service.create_workflow(
            StudioWorkflowCreate(
                slug="parity-valid",
                name="Parity Valid",
                stages=stages,
                transitions=transitions,
            )
        )
        assert created.slug == "parity-valid"
        updated = service.update_workflow(
            "parity-valid",
            StudioWorkflowUpdate(stages=stages, transitions=transitions),
        )
        assert updated.slug == "parity-valid"
        published = service.publish_workflow("parity-valid")
        assert published.slug == "parity-valid"


# ---------------------------------------------------------------------------
# AC10: AST conformance — no other function calls >=2 validators of the set
# ---------------------------------------------------------------------------


def _direct_called_validators(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Collect validator names called directly inside fn_node (excluding nested defs)."""
    called: set[str] = set()
    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in STUDIO_WORKFLOW_VALIDATORS:
                called.add(node.func.id)
            elif (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in STUDIO_WORKFLOW_VALIDATORS
            ):
                called.add(node.func.attr)
        stack.extend(ast.iter_child_nodes(node))
    return called


def _find_duplicate_validator_calls_in_source(source: str, label: str) -> list[str]:
    if sum(1 for name in STUDIO_WORKFLOW_VALIDATORS if name in source) < 2:
        return []
    tree = ast.parse(source, filename=label)
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name == "validate_workflow_definition":
            continue
        called = _direct_called_validators(node)
        if len(called) >= 2:
            offenders.append(f"{label}:{node.name} ({', '.join(sorted(called))})")
    return offenders


@pytest.fixture(scope="module")
def _server_python_sources() -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []
    for subdir in ("server/loregarden", "server/tests"):
        base = REPO_ROOT / subdir
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            sources.append((rel, path.read_text(encoding="utf-8")))
    return sources


@pytest.mark.registry
def test_no_other_function_calls_two_or_more_studio_workflow_validators(
    _server_python_sources: list[tuple[str, str]],
) -> None:
    """AC10: Only validate_workflow_definition may call >=2 validators from the
    Studio workflow validator set across server/loregarden and server/tests.
    """
    offenders: list[str] = []
    for rel, text in _server_python_sources:
        offenders.extend(_find_duplicate_validator_calls_in_source(text, rel))
    assert offenders == [], (
        "Functions calling >=2 Studio workflow validators must delegate to "
        f"validate_workflow_definition: {offenders}"
    )


def test_validator_conformance_scanner_catches_planted_duplicate_caller() -> None:
    """Break-pass (AC10): prove the AST scanner reports a function calling two
    validators, allows a single-validator caller, and exempts validate_workflow_definition.
    """
    planted = """
def bad_caller(session, stages):
    validate_stage_agent_ids(session, stages)
    validate_stage_skill_names(stages)

def single_caller(session, stages, transitions):
    validate_agent_groups(session, stages, transitions)

def validate_workflow_definition(session, stages, transitions):
    validate_stage_agent_ids(session, stages)
    validate_stage_skill_names(stages)
"""
    offenders = _find_duplicate_validator_calls_in_source(planted, "in_memory.py")
    assert len(offenders) == 1
    assert offenders[0].startswith("in_memory.py:bad_caller ")
