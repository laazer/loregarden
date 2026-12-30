"""`operation_call`: the one way any transport reaches an operation."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from loregarden.models.domain import Ticket
from loregarden.services.operations.agent_rules_operations import AGENT_RULES_OPERATIONS
from loregarden.services.operations.archetype import ARCHETYPE_OPERATIONS
from loregarden.services.operations.asserted_claims import ASSERTED_CLAIMS
from loregarden.services.operations.block_catalog_operations import (
    BLOCK_CATALOG_OPERATIONS,
)
from loregarden.services.operations.canary_operations import CANARY_OPERATIONS
from loregarden.services.operations.canary_purge_operations import CANARY_PURGE_OPERATIONS
from loregarden.services.operations.chat_capture_operations import CHAT_CAPTURE_OPERATIONS
from loregarden.services.operations.chat_history_operations import CHAT_HISTORY_OPERATIONS
from loregarden.services.operations.chat_ticket_operations import CHAT_TICKET_OPERATIONS
from loregarden.services.operations.chat_wait_operations import CHAT_WAIT_OPERATIONS
from loregarden.services.operations.claude_login_operations import CLAUDE_LOGIN_OPERATIONS
from loregarden.services.operations.conceptual import CONCEPTUAL_OPERATIONS
from loregarden.services.operations.delivery_operations import DELIVERY_OPERATIONS
from loregarden.services.operations.detached_orchestration_operations import (
    DETACHED_ORCHESTRATION_OPERATIONS,
)
from loregarden.services.operations.disk_operations import DISK_OPERATIONS
from loregarden.services.operations.docker_capacity_operations import DOCKER_CAPACITY_OPERATIONS
from loregarden.services.operations.document_reanchor_operations import (
    DOCUMENT_REANCHOR_OPERATIONS,
)
from loregarden.services.operations.fallback_chain_operations import FALLBACK_CHAIN_OPERATIONS
from loregarden.services.operations.finding_occurrence_operations import (
    FINDING_OCCURRENCE_OPERATIONS,
)
from loregarden.services.operations.fix_coverage_operations import FIX_COVERAGE_OPERATIONS
from loregarden.services.operations.friction_operations import FRICTION_OPERATIONS
from loregarden.services.operations.github_issue_operations import GITHUB_ISSUE_OPERATIONS
from loregarden.services.operations.handoff_operations import HANDOFF_OPERATIONS
from loregarden.services.operations.initiatives import INITIATIVES
from loregarden.services.operations.integration_branch_repairs import INTEGRATION_BRANCH_REPAIRS
from loregarden.services.operations.intervention_operations import INTERVENTION_OPERATIONS
from loregarden.services.operations.memory_discredit import MEMORY_DISCREDIT
from loregarden.services.operations.memory_operations import MEMORY_OPERATIONS
from loregarden.services.operations.merge_queue_ops import MERGE_QUEUE_OPS
from loregarden.services.operations.operator_questions import OPERATOR_QUESTIONS
from loregarden.services.operations.operator_relay import OPERATOR_RELAY
from loregarden.services.operations.organization_operations import ORGANIZATION_OPERATIONS
from loregarden.services.operations.path_claim_operations import PATH_CLAIM_OPERATIONS
from loregarden.services.operations.pull_request_merges import PULL_REQUEST_MERGES
from loregarden.services.operations.push_footprint_operations import PUSH_FOOTPRINT_OPERATIONS
from loregarden.services.operations.research_record import RESEARCH_RECORD
from loregarden.services.operations.retrieval_operations import RETRIEVAL_OPERATIONS
from loregarden.services.operations.review_operations import REVIEW_OPERATIONS
from loregarden.services.operations.run_callbacks import RUN_CALLBACKS
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    OperationUnavailable,
    ReadOperationWrote,
)
from loregarden.services.operations.stage_asks import STAGE_ASKS
from loregarden.services.operations.studio_role_file_operations import STUDIO_ROLE_FILE_OPERATIONS
from loregarden.services.operations.studio_skill_operations import STUDIO_SKILL_OPERATIONS
from loregarden.services.operations.survey_queue import SURVEY_QUEUE
from loregarden.services.operations.ticket_checkout_release_operations import (
    TICKET_CHECKOUT_RELEASE_OPERATIONS,
)
from loregarden.services.operations.ticket_links import TICKET_LINKS
from loregarden.services.operations.ticket_lists import TICKET_LISTS
from loregarden.services.operations.ticket_plan_operations import TICKET_PLAN_OPERATIONS
from loregarden.services.operations.ticket_reads import TICKET_READS
from loregarden.services.operations.ticket_requeue import TICKET_REQUEUE
from loregarden.services.operations.ticket_writes import TICKET_WRITES
from loregarden.services.operations.ux_answers_operations import UX_ANSWERS_OPERATIONS
from loregarden.services.operations.version_operations import VERSION_OPERATIONS
from loregarden.services.operations.visual_qa_operations import VISUAL_QA_OPERATIONS
from loregarden.services.operations.wait_operations import WAIT_OPERATIONS
from loregarden.services.operations.workspace_metrics_operations import (
    WORKSPACE_METRICS_OPERATIONS,
)
from loregarden.services.operations.workspace_operations import WORKSPACE_OPERATIONS
from loregarden.services.operations.workspace_preview_operations import (
    WORKSPACE_PREVIEW_OPERATIONS,
)
from loregarden.services.operations.worktree_setup_operations import WORKTREE_SETUP_OPERATIONS
from loregarden.services.operations.wrong_result_operations import (
    WRONG_RESULT_OPERATIONS,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from pydantic import BaseModel, ValidationError
from sqlalchemy import event
from sqlmodel import Session

logger = logging.getLogger(__name__)

OPERATIONS: Mapping[OperationId, Operation] = {
    op.id: op
    for op in (
        *TICKET_READS,
        *TICKET_LISTS,
        *TICKET_LINKS,
        *CONCEPTUAL_OPERATIONS,
        *RUN_CALLBACKS,
        *MERGE_QUEUE_OPS,
        *INITIATIVES,
        *ARCHETYPE_OPERATIONS,
        *TICKET_REQUEUE,
        *MEMORY_DISCREDIT,
        *SURVEY_QUEUE,
        *RESEARCH_RECORD,
        *MEMORY_OPERATIONS,
        *DOCKER_CAPACITY_OPERATIONS,
        *DETACHED_ORCHESTRATION_OPERATIONS,
        *PUSH_FOOTPRINT_OPERATIONS,
        *FALLBACK_CHAIN_OPERATIONS,
        *WORKTREE_SETUP_OPERATIONS,
        *CANARY_PURGE_OPERATIONS,
        *TICKET_CHECKOUT_RELEASE_OPERATIONS,
        *DISK_OPERATIONS,
        *BLOCK_CATALOG_OPERATIONS,
        *INTERVENTION_OPERATIONS,
        *VERSION_OPERATIONS,
        *CHAT_WAIT_OPERATIONS,
        *CHAT_HISTORY_OPERATIONS,
        *CHAT_CAPTURE_OPERATIONS,
        *CLAUDE_LOGIN_OPERATIONS,
        *CANARY_OPERATIONS,
        *STUDIO_ROLE_FILE_OPERATIONS,
        *STUDIO_SKILL_OPERATIONS,
        *WORKSPACE_METRICS_OPERATIONS,
        *WORKSPACE_PREVIEW_OPERATIONS,
        *RETRIEVAL_OPERATIONS,
        *REVIEW_OPERATIONS,
        *WAIT_OPERATIONS,
        *GITHUB_ISSUE_OPERATIONS,
        *ORGANIZATION_OPERATIONS,
        *WORKSPACE_OPERATIONS,
        *TICKET_WRITES,
        *PULL_REQUEST_MERGES,
        *INTEGRATION_BRANCH_REPAIRS,
        *DELIVERY_OPERATIONS,
        *OPERATOR_QUESTIONS,
        *OPERATOR_RELAY,
        *ASSERTED_CLAIMS,
        *PATH_CLAIM_OPERATIONS,
        *HANDOFF_OPERATIONS,
        *STAGE_ASKS,
        *VISUAL_QA_OPERATIONS,
        *UX_ANSWERS_OPERATIONS,
        *FIX_COVERAGE_OPERATIONS,
        *FRICTION_OPERATIONS,
        *FINDING_OCCURRENCE_OPERATIONS,
        *WRONG_RESULT_OPERATIONS,
        *CHAT_TICKET_OPERATIONS,
        *TICKET_PLAN_OPERATIONS,
        *DOCUMENT_REANCHOR_OPERATIONS,
        *AGENT_RULES_OPERATIONS,
    )
}

#: Set to "1" (the test suite does) to make a read operation that writes raise
#: instead of logging a warning.
STRICT_READS_ENV = "LOREGARDEN_STRICT_READ_OPERATIONS"


@contextmanager
def operation_call(
    session: Session, operation_id: OperationId, caller: Caller
) -> Iterator[Operation]:
    """Enter an operation on behalf of `caller`.

    Refuses a transport the operation is not offered on, and holds a read
    operation to writing nothing for as long as the block runs.
    """
    operation = OPERATIONS[operation_id]
    reason = operation.unavailable_on.get(caller.transport)
    if reason is not None:
        raise OperationUnavailable(operation_id, caller.transport, reason)
    if operation.effect is Effect.READ:
        with _writes_refused(session, operation_id):
            yield operation
    else:
        yield operation


def run_operation(
    session: Session,
    operation_id: OperationId,
    arguments: Mapping[str, Any],
    caller: Caller,
) -> Any:
    """Validate `arguments` against the operation's model, run it, and word the
    result for the caller's transport (`Operation.replies`)."""
    with operation_call(session, operation_id, caller) as operation:
        args: BaseModel = _validated(session, operation, arguments)
        result = operation.handler(session, args, caller)
        reply = operation.replies.get(caller.transport)
        return result if reply is None else reply(session, result)


def _validated(session: Session, operation: Operation, arguments: Mapping[str, Any]) -> BaseModel:
    """`arguments` as the operation's args model, refused as the operation words it.

    An operation that declares no `ticket_named_refusal` — the default, and ~20
    operations' answer — takes the first branch: the raw `ValidationError`, and
    no ticket resolved, so nothing is added to its failure path.
    """
    named = operation.ticket_named_refusal
    if named is None:
        return operation.args.model_validate(arguments)
    try:
        return operation.args.model_validate(arguments)
    except ValidationError as exc:
        ticket = _ticket_named(session, named.ticket_arg, arguments)
        if ticket is None:
            # The lookup is best-effort WORDING. A caller whose real mistake was
            # a bad payload must not be told only that its ticket id is unknown.
            raise
        reasons = "; ".join(str(error["msg"]) for error in exc.errors())
        raise ValueError(
            f"{named.subject} for {ticket.external_id} not recorded: {reasons}"
        ) from exc


def _ticket_named(session: Session, ticket_arg: str, arguments: Mapping[str, Any]) -> Ticket | None:
    """The ticket `arguments` names, or None when it names none that resolves.

    Read from the raw arguments, because the model that would have coerced them
    is the thing that just refused them.
    """
    identifier = str(arguments.get(ticket_arg) or "").strip()
    if not identifier:
        return None
    try:
        return OrchestrationCallbackService(session).resolve_ticket(ticket_id=identifier)
    except ValueError:
        # Not swallowed: the caller gets the original ValidationError, which is
        # the refusal it can act on. `TicketNotFound` and
        # `AmbiguousTicketReference` are both ValueErrors.
        return None


@contextmanager
def _writes_refused(session: Session, operation_id: OperationId) -> Iterator[None]:
    """Catch a read operation flushing changes.

    A read that writes moves `updated_at` with no event behind it and creates
    rows as a side effect (lg-workflow-integrity-606, lg-milestone-that-2196).
    Strict mode raises before the flush, so nothing is written. Otherwise the
    write goes ahead, since failing an operator's page over it would be worse,
    and the warning names the operation and what it changed so it is fixed.
    A raw `session.execute(update(...))` bypasses the flush and is not caught.
    """

    def before_flush(flushing: Session, _context: object, _instances: object) -> None:
        changed = sorted(
            {
                type(obj).__name__
                for obj in (*flushing.new, *flushing.deleted, *flushing.dirty)
                if obj in flushing.new or obj in flushing.deleted or flushing.is_modified(obj)
            }
        )
        if not changed:
            return
        if os.environ.get(STRICT_READS_ENV) == "1":
            raise ReadOperationWrote(f"read operation {operation_id} wrote {changed}")
        logger.warning("read operation %s wrote %s", operation_id, changed)

    event.listen(session, "before_flush", before_flush)
    try:
        yield
    finally:
        event.remove(session, "before_flush", before_flush)
