"""What a prompt lost on its way to the agent, said out loud.

Three things can quietly remove content from an assembled prompt: a size cap
that bites, a threshold placeholder that resolves to nothing, and a value a
producer computed for the prompt that the final string never carried. All three
leave the run looking normal — the gatekeeper agent lost its entire
approve/reject contract to the first and nothing anywhere said so
(lg-workflow-integrity-91), a de-numbered sentence still reads as complete
prose, and the third leaves no mark in the prompt at all.

So all three are reported where an operator reviewing the ticket will find them, as
an artifact on the ticket rather than only a log line. They live here rather
than on the executor because they are about the prompt's own losses, and the
executor class is already the largest thing in this package.
"""

from __future__ import annotations

from collections.abc import Sequence

from loregarden.agents.prompt_blocks import ProducedValue, PromptTruncation
from loregarden.models.domain import AgentRun, ArtifactKind, Ticket
from loregarden.services.canary_prompt_losses import (
    TRUNCATED_TITLE,
    UNCONSUMED_TITLE,
    UNRESOLVED_TITLE,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.thresholds.interpolate import UnresolvedThreshold
from sqlmodel import Session


def _attach(session: Session, ticket: Ticket, run: AgentRun, *, title: str, message: str) -> None:
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.ERROR,
        title=title,
        content={
            "message": message,
            "run_code": run.run_code,
            "agent_id": run.agent_id,
            "stage_key": run.stage_key or "",
            "command": "",
        },
        run_id=run.id,
    )


def _sibling_sentence(title: str, stage: str, tail: str, *, sibling_wrote_a_row: bool) -> str:
    """The cross-reference to the other loss notice, or "" when there is no other.

    Scoped to the case the design record scopes it to: *when both notices fire
    on one run*. An unconditional cross-reference sends an operator to search
    the Outputs table for a row nothing wrote, and the commonest truncation
    there is — a long role body on a ticket whose chain carries no documents —
    has no sibling at all. A notice that points at a row that does not exist
    teaches an operator to distrust the notices, which is the one thing this
    whole channel cannot afford.
    """
    if not sibling_wrote_a_row:
        return ""
    return f'\n\nA sibling row, "{title} — {stage}", {tail}'


def report_prompt_truncations(
    session: Session,
    ticket: Ticket,
    run: AgentRun,
    truncations: list[PromptTruncation],
    *,
    unconsumed: Sequence[ProducedValue] = (),
) -> None:
    """Say out loud that an agent was handed less than the prompt intended.

    A cap that bites removes instructions the agent is then judged against, and
    it used to do so with no log, no artifact and no trace. `titled_block`
    already logged; this puts it on the ticket.

    `unconsumed` is what the other reporter is about to be handed, and it is
    read for one thing only: whether the sibling row this message would name
    will exist. It defaults to empty so a caller that does not know errs toward
    saying less, never toward naming a row nothing wrote.
    """
    if not truncations:
        return
    detail = "\n".join(f" - {record.describe()}" for record in truncations)
    stage = run.stage_key or run.agent_id
    _attach(
        session,
        ticket,
        run,
        title=f"{TRUNCATED_TITLE} — {stage}",
        message=(
            "This run's prompt exceeded its size caps and was cut before the "
            f"agent saw it:\n{detail}\n\n"
            "The agent was judged on instructions it did not fully receive. Cuts "
            "are made at a section boundary, so what arrived is whole sections — "
            "but the dropped ones are gone. Shorten the source document or raise "
            "the cap."
            + _sibling_sentence(
                UNCONSUMED_TITLE,
                stage,
                "names which of them the agent never received.",
                sibling_wrote_a_row=bool(unconsumed),
            )
        ),
    )


def report_unresolved_thresholds(
    session: Session, ticket: Ticket, run: AgentRun, unresolved: list[UnresolvedThreshold]
) -> None:
    """Say out loud that a prompt quoted a threshold nothing could resolve.

    Reported beside the truncations and for the same reason: the agent was handed
    a sentence with `[unresolved threshold KEY]` where a number belonged.
    """
    if not unresolved:
        return
    detail = "\n".join(f" - {item.describe()}" for item in unresolved)
    _attach(
        session,
        ticket,
        run,
        title=f"{UNRESOLVED_TITLE} — {run.stage_key or run.agent_id}",
        message=(
            "This run's prompt carried a threshold placeholder that resolved to "
            f"nothing:\n{detail}\n\n"
            "The agent read `[unresolved threshold KEY]` where a number belonged. "
            "Register the key in `services/thresholds/registry.py`, or repoint the "
            "row's locator at the constant it was renamed to."
        ),
    )


def report_unconsumed_context(
    session: Session,
    ticket: Ticket,
    run: AgentRun,
    unconsumed: list[ProducedValue],
    *,
    truncations: Sequence[PromptTruncation] = (),
) -> None:
    """Say out loud that a value computed for this prompt never reached the agent.

    Its own row rather than a section inside the truncation notice: a value can
    go unconsumed with no truncation at all, so nesting it there would make the
    commonest case unreportable. One row per run with one ` - ` line per entry,
    never a row per value — `ANCESTOR_DOCUMENT_LIMIT` is 20 and 13 truncation
    rows already sit on one live ticket, so a row per value would make the
    Outputs table the notice. The list is uncapped: a notice whose whole subject
    is silent loss must not itself drop lines.
    """
    if not unconsumed:
        return
    detail = "\n".join(f" - {value.describe()}" for value in unconsumed)
    stage = run.stage_key or run.agent_id
    _attach(
        session,
        ticket,
        run,
        title=f"{UNCONSUMED_TITLE} — {stage}",
        message=(
            "A value was computed for this run's prompt and the agent never "
            f"received it:\n{detail}\n\n"
            "Unlike a threshold placeholder, which leaves `[unresolved threshold "
            "KEY]` in the text, an unconsumed producer value leaves no mark in "
            "the prompt at all: the agent was handed a prompt that reads as "
            "complete. Shorten the source document or raise the block's cap, then "
            "re-run the stage."
            + _sibling_sentence(
                TRUNCATED_TITLE,
                stage,
                "says how much was cut.",
                sibling_wrote_a_row=bool(truncations),
            )
        ),
    )
