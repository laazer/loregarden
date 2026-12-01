"""`validate_stage_agent_ids` reads every place a stage names an agent."""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.models.domain import StudioWorkflowStage
from loregarden.models.domain.schemas import ClassifyRoute, ParallelAgentSpec
from loregarden.services import studio_workflow_validation
from loregarden.services.studio_workflow_validation import validate_stage_agent_ids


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
