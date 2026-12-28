"""Vocabulary for a question a workflow agent asks the operator (`services.operator_questions`).

The agent states how sure it is, how hard its default is to undo, and whether
it thinks the question should stop the stage. The server then applies a floor:
some questions block whatever the agent said, and each such reason is named.
"""

from __future__ import annotations

from enum import StrEnum

from loregarden.models.domain.enums import ApprovalKind


class QuestionConfidence(StrEnum):
    """How sure the asking agent is of its default."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class QuestionReversibility(StrEnum):
    """What it costs to undo the default if the operator overrides it."""

    #: A later stage re-runs and the work changes; nothing outside the branch moved.
    EASY = "easy"
    #: Undoing it means redoing a stage's work or rewriting tests already relied on.
    COSTLY = "costly"
    #: Something leaves the branch: data, an external system, a published artifact.
    IRREVERSIBLE = "irreversible"


class QuestionBlockReason(StrEnum):
    """Why a question stops the stage instead of carrying on with its default."""

    #: The agent said so.
    AGENT_ASKED = "agent_asked"
    #: The agent is not confident enough in its default to build on it, and did
    #: not show that the default stays on the ticket's own branch.
    LOW_CONFIDENCE = "low_confidence"
    #: The default cannot be undone by re-running a stage.
    IRREVERSIBLE = "irreversible"
    #: The answer changes what an earlier stage settled: criteria, scope or tests.
    CHANGES_REQUIREMENTS = "changes_requirements"
    #: The default writes outside the ticket's branch: another branch, or another
    #: workspace's repository. It is never applied without the operator's answer.
    WRITES_OUTSIDE_BRANCH = "writes_outside_branch"


class DefaultScope(StrEnum):
    """Where a question's default writes, as checked against the ticket (`question_default_scope`)."""

    #: Only this ticket's own branch, in its own workspace's repository.
    TICKET_BRANCH = "ticket_branch"
    #: Another branch or another workspace's repository.
    OUTSIDE_BRANCH = "outside_branch"
    #: The agent did not say what the default changes, so nothing was checked.
    UNDECLARED = "undeclared"


class QuestionOutcome(StrEnum):
    """How an operator question was settled, as its answer records it."""

    CONFIRMED = "confirmed"
    OVERRIDDEN = "overridden"


#: Pending rows of these kinds do not mean the next move is a person's: the
#: run carries on past them. Readers that treat any pending approval as "a
#: person must act" (lane release, `awaiting` writers) must leave them out.
ADVISORY_APPROVAL_KINDS: frozenset[ApprovalKind] = frozenset({ApprovalKind.OPERATOR_QUESTION})


#: The kinds whose answer re-runs a stage (`ApprovalService._apply_ticket_resolution`
#: dispatches each): a park re-dispatches it, a decision or an operator's
#: override requeues it. A gate or rework pause is not here: answering a stale one
#: on a closed ticket marks or routes a stage and moves nothing, and operators do
#: clear them that way. Here rather than in `services.approval_resolution`
#: because the closed-workflow guard (`db/`) closes them too.
STAGE_RERUNNING_APPROVAL_KINDS: frozenset[ApprovalKind] = frozenset(
    {
        ApprovalKind.STAGE_PARK,
        ApprovalKind.BLOCK_DECISION,
        ApprovalKind.OPERATOR_QUESTION,
    }
)
