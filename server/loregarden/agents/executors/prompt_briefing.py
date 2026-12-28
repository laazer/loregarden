"""The inherited-wisdom block, and the single point its telemetry is recorded at.

Lifted out of `CliAgentExecutor` whole: the briefing seam is one cohesive thing
— what the briefing is given to work with, who is refused it, and the row that
says an assembly happened — and the executor class is already the largest thing
in this package.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from loregarden.agents.inherited_wisdom import InheritedWisdom, build_inherited_wisdom
from loregarden.models.domain import AgentRun, MemoryBriefingAssembly, Ticket, Workspace
from loregarden.services.initiative_coverage import initiative_workspace_slugs
from loregarden.services.learning_outcomes import confidence_for
from loregarden.services.memory_briefing_telemetry import record_briefing
from loregarden.services.symbol_map import claim_verdicts
from sqlmodel import Session


def _bound_briefing(
    session: Session, ticket: Ticket, workspace: Workspace, repo_root: Path
) -> InheritedWisdom:
    """The briefing, with everything only the control plane can supply bound in.

    `inherited_wisdom` deliberately opens no database, so the confidence and
    grounding lookups are bound here. `repo_root` is handed in rather than
    derived again — a second `resolve_ticket_root` is where a correct-looking
    answer gets reported, because the verdict would then be computed against a
    tree the prompt does not describe.

    The recall SCOPE (lg-carry-product-3288) is derived here for the same
    reason: a lesson recorded while building one workspace of an initiative is
    evidence about the work in every other workspace of it, and a stage agent
    reading its own prompt never calls a tool, so this binding is the only way
    those lessons reach it. `workspace` comes from `workspace_for_ticket`, so
    `workspace.slug` is this ticket's own workspace and leads the derived list
    — which is what lets ONE fact serve both the recall tie-break and the
    grounding partition. It is the CHECKOUT's slug, which is the question
    `claim_verdicts` is actually being asked: is this claim's code in the tree
    `repo_root` points at.

    Called from `inherited_context` below and nowhere else: that function is
    the single recording point for the briefing's telemetry, and an assembly
    that skipped it would reopen the blindness the row exists to close.
    """
    return build_inherited_wisdom(
        ticket,
        initiative_workspace_slugs(session, ticket),
        confidence_lookup=partial(confidence_for, session),
        grounding_lookup=partial(claim_verdicts, session, workspace.id, repo_root),
    )


def inherited_context(
    session: Session,
    ticket: Ticket,
    run: AgentRun,
    workspace: Workspace,
    *,
    is_verify: bool,
    assembly_source: MemoryBriefingAssembly,
    repo_root: Path,
) -> str:
    """The inherited-wisdom block, and THE single recording point for its telemetry.

    Every briefing assembly is recorded here, including the verify case,
    which records a SKIPPED row: a verify stage really did assemble a prompt
    and deliberately carried no briefing, and writing nothing would make it
    indistinguishable from a run whose telemetry write silently failed.

    Do not assemble a briefing anywhere else in the prompt blocks. The
    aggregate over `memory_briefings` is denominated over runs precisely so
    that a seam which stopped recording shows up as a hole; a second,
    unrecorded assembly reopens the blindness this exists to close.

    The observed-outcome ladder (178) rides on this seam: the briefing is
    ranked and annotated by `learning_outcomes.confidence_for`, and
    `record_briefing` links the learnings it injected to this run.

    Note for whoever extends the figures: `RECALL_CANDIDATE_CAP`
    (`services/memory_store.py`) is a second, still-unreported truncation
    bound. The `truncated` flag covers the prompt-character cap only, not a
    vault that has outgrown the candidate budget.

    What the briefing is given to work with — the scope it recalls over
    and the two session-backed lookups — is `_bound_briefing` above.

    Never raises — `record_briefing` swallows its own failures, the
    grounding lookup runs inside the briefing's own never-raising guard,
    and this function adds none of its own.
    """
    if is_verify:
        record_briefing(
            session,
            run,
            ticket,
            InheritedWisdom.not_attempted(),
            skipped=True,
            assembly_source=assembly_source,
        )
        return ""
    result = _bound_briefing(session, ticket, workspace, repo_root)
    record_briefing(
        session,
        run,
        ticket,
        result,
        skipped=False,
        assembly_source=assembly_source,
    )
    return result.text
