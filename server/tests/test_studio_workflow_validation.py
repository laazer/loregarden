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
from tests.repo_paths import OWN_CHECKOUT_ROOT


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
        base = OWN_CHECKOUT_ROOT / subdir
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(OWN_CHECKOUT_ROOT).as_posix()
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


# ---------------------------------------------------------------------------
# Break pass — mutants that survived the tests above
# ---------------------------------------------------------------------------


def _validate_workflow_definition_source_calls() -> set[str]:
    """The validators `validate_workflow_definition` actually calls, read from its source."""
    source = (
        OWN_CHECKOUT_ROOT / "server/loregarden/services/studio_workflow_validation.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source, filename="studio_workflow_validation.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "validate_workflow_definition":
            called: set[str] = set()
            for child in ast.walk(node):
                if isinstance(child, ast.Call) and isinstance(child.func, ast.Name):
                    called.add(child.func.id)
                elif isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                    called.add(child.func.attr)
            return called
    raise AssertionError("validate_workflow_definition not found in its own module")


def test_the_validator_set_is_exactly_what_validate_workflow_definition_calls() -> None:
    """Weakness: STUDIO_WORKFLOW_VALIDATORS is hand-written, so a validator added to
    validate_workflow_definition but not to the set is silently exempt from the AC10
    scan — the conformance test would keep passing while covering less than it claims.
    """
    assert _validate_workflow_definition_source_calls() == set(STUDIO_WORKFLOW_VALIDATORS)


def test_the_conformance_corpus_reads_the_files_the_criterion_names(
    _server_python_sources: list[tuple[str, str]],
) -> None:
    """Weakness: the AC10 scan asserts `offenders == []`, which an empty or truncated
    corpus satisfies. Narrowing the fixture (rglob -> glob, or one subtree instead of
    two) would leave it green while reading almost nothing.
    """
    by_path = dict(_server_python_sources)
    for named in (
        "server/tests/test_shipped_sprite_workflows.py",
        "server/tests/test_product_tdd_template_migration.py",
        "server/loregarden/services/studio_workflow_validation.py",
        "server/loregarden/services/studio_service.py",
    ):
        assert named in by_path, f"AC10 corpus does not read {named}"
        assert by_path[named].strip(), f"AC10 corpus read {named} as empty"
    # Both trees, nested, not just their top level.
    assert sum(1 for rel in by_path if rel.startswith("server/loregarden/")) > 100
    assert sum(1 for rel in by_path if rel.startswith("server/tests/")) > 100


def test_the_scanner_flags_a_caller_naming_exactly_two_validators() -> None:
    """Weakness: the scanner's text prefilter is `< 2` distinct validator names, and the
    planted control above names three. Widening it to `< 3` would skip every file whose
    offending function calls exactly two — the smallest real violation there is.
    """
    planted = """
def bad_caller(session, stages):
    validate_stage_agent_ids(session, stages)
    validate_has_terminal_stage(stages)
"""
    assert sum(1 for name in STUDIO_WORKFLOW_VALIDATORS if name in planted) == 2
    offenders = _find_duplicate_validator_calls_in_source(planted, "two_only.py")
    assert offenders == [
        "two_only.py:bad_caller (validate_has_terminal_stage, validate_stage_agent_ids)"
    ]


def test_the_scanner_flags_module_qualified_validator_calls() -> None:
    """Weakness: the planted control calls validators as bare names only, so dropping the
    scanner's ast.Attribute branch keeps every test green — while the way studio_service
    could most easily reintroduce the duplication (`studio_workflow_validation.validate_x`)
    goes unseen.
    """
    planted = """
def bad_caller(session, stages, transitions):
    studio_workflow_validation.validate_stage_agent_ids(session, stages)
    studio_workflow_validation.validate_agent_groups(session, stages, transitions)
"""
    offenders = _find_duplicate_validator_calls_in_source(planted, "qualified.py")
    assert len(offenders) == 1
    assert offenders[0].startswith("qualified.py:bad_caller ")


def test_the_scanner_reads_methods_inside_a_class() -> None:
    """Weakness: every planted control is a module-level def, but the real duplication
    lived in StudioService methods. A scanner that stopped at ClassDef would report the
    tree clean exactly where the defect was."""
    planted = """
class StudioService:
    def create_workflow(self, body):
        validate_stage_agent_ids(self.session, body.stages)
        validate_stage_skill_names(body.stages)
"""
    offenders = _find_duplicate_validator_calls_in_source(planted, "in_class.py")
    assert len(offenders) == 1
    assert offenders[0].startswith("in_class.py:create_workflow ")


def _stages_with_group_route_violation() -> list[StudioWorkflowStage]:
    """Two grouped steps whose pass route does not run one into the other.

    Only `validate_agent_groups` refuses this, and only when it is handed the
    workflow's transitions — the pass from 'plan' resolves to 'done', not to 'build'.
    """
    return [
        StudioWorkflowStage(key="plan", name="Plan", order=0, agent_id="planner", agent_group="g"),
        StudioWorkflowStage(
            key="build", name="Build", order=1, agent_id="planner", agent_group="g"
        ),
        StudioWorkflowStage(key="done", name="Done", order=2, agent_id="", terminal=True),
    ]


def _group_route_transitions() -> list[dict[str, str]]:
    return [{"from": "plan", "to": "done", "when": ""}, {"from": "build", "to": "done", "when": ""}]


def test_a_transition_only_violation_is_refused_by_every_studio_path(isolated_db) -> None:
    """Weakness: all three planted violations above are properties of the stage list
    alone, so a call site that reached validate_workflow_definition with `[]` for
    transitions (or dropped the argument's wiring) would pass the parity test while
    validate_agent_groups silently stopped checking the route.
    """
    from loregarden.services.studio_workflow_validation import validate_workflow_definition

    bad_stages = _stages_with_group_route_violation()
    transitions = _group_route_transitions()

    with Session(isolated_db) as session:
        # The same stages with no transitions are NOT refused: the message below can
        # only come from transitions actually reaching the validator.
        validate_workflow_definition(session, bad_stages, [])

        with pytest.raises(ValueError) as direct_exc:
            validate_workflow_definition(session, bad_stages, transitions)
        expected_msg = str(direct_exc.value)
        assert "not consecutive on the workflow's route" in expected_msg

        service = StudioService(session)

        with pytest.raises(ValueError) as create_exc:
            service.create_workflow(
                StudioWorkflowCreate(
                    slug="group-route-create",
                    name="Group Route Create",
                    stages=bad_stages,
                    transitions=transitions,
                )
            )
        assert str(create_exc.value) == expected_msg

        service.create_workflow(
            StudioWorkflowCreate(
                slug="group-route-update",
                name="Group Route Update",
                stages=_valid_workflow_stages(),
                transitions=_valid_workflow_transitions(),
            )
        )
        with pytest.raises(ValueError) as update_exc:
            service.update_workflow(
                "group-route-update",
                StudioWorkflowUpdate(stages=bad_stages, transitions=transitions),
            )
        assert str(update_exc.value) == expected_msg

        session.add(
            StudioWorkflow(
                slug="group-route-publish",
                name="Group Route Publish",
                stages_json=json.dumps([s.model_dump() for s in bad_stages]),
                transitions_json=json.dumps(transitions),
                gate_commands_json="[]",
            )
        )
        session.commit()
        with pytest.raises(ValueError) as publish_exc:
            service.publish_workflow("group-route-publish")
        assert str(publish_exc.value) == expected_msg


def test_validate_workflow_definition_reports_the_first_violation_in_its_fixed_order(
    isolated_db,
) -> None:
    """Weakness: the docstring calls the validator order load-bearing — the parity tests
    only hold while all four paths check in the same sequence — and no test pinned it.
    Reordering the body would keep every single-violation test green and silently change
    which message each of the four paths reports for a workflow that breaks two rules.
    """
    from loregarden.services.studio_workflow_validation import validate_workflow_definition

    stages = _valid_workflow_stages()
    stages[0].agent_id = "nonexistent-planted-agent"
    stages[0].skill_name = "nonexistent-planted-skill"

    with Session(isolated_db) as session:
        with pytest.raises(ValueError) as refused:
            validate_workflow_definition(session, stages, _valid_workflow_transitions())
        # agent ids are checked before skill names.
        assert "unknown agent" in str(refused.value)
        assert "unknown skill" not in str(refused.value)
