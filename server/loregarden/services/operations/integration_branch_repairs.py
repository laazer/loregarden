"""Repairing a tree's integration branch, as an operation.

`loregarden_repair_integration_branch` on MCP and the CLI. No page offers it
yet: the conflict card is where an operator meets the problem, and triage
reads that card. See `integration_branch_repair` for what the repair does.
"""

from __future__ import annotations

from loregarden.services.integration_branch_repair import (
    IntegrationRepair,
    repair_integration_branch,
)
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class IntegrationBranchRepairArgs(BaseModel):
    model_config = ConfigDict(extra="ignore", use_attribute_docstrings=True)

    ticket_id: str
    """Any ticket in the tree: Loregarden ticket UUID or external id."""


def _repair(
    session: Session, args: IntegrationBranchRepairArgs, _caller: Caller
) -> IntegrationRepair:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=args.ticket_id)
    return repair_integration_branch(session, ticket)


INTEGRATION_BRANCH_REPAIRS = (
    Operation(
        id=OperationId.INTEGRATION_BRANCH_REPAIR,
        effect=Effect.WRITE,
        args=IntegrationBranchRepairArgs,
        handler=_repair,
        unavailable_on={
            Transport.REST: (
                "No page offers it yet. The conflict card is where it is needed, and "
                "triage, which reads that card, calls it over MCP."
            ),
        },
    ),
)
