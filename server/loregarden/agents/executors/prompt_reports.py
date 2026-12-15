"""What a prompt lost on its way to the agent, said out loud.

Two things can quietly remove content from an assembled prompt: a size cap that
bites, and a threshold placeholder that resolves to nothing. Both leave the run
looking normal — the gatekeeper agent lost its entire approve/reject contract to
the first and nothing anywhere said so (lg-workflow-integrity-91), and a
de-numbered sentence still reads as complete prose.

So both are reported where an operator reviewing the ticket will find them, as
an artifact on the ticket rather than only a log line. They live here rather
than on the executor because they are about the prompt's own losses, and the
executor class is already the largest thing in this package.
"""

from __future__ import annotations

from loregarden.agents.prompt_blocks import PromptTruncation
from loregarden.models.domain import AgentRun, ArtifactKind, Ticket
from loregarden.services.canary_prompt_losses import TRUNCATED_TITLE, UNRESOLVED_TITLE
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


def report_prompt_truncations(
    session: Session, ticket: Ticket, run: AgentRun, truncations: list[PromptTruncation]
) -> None:
    """Say out loud that an agent was handed less than the prompt intended.

    A cap that bites removes instructions the agent is then judged against, and
    it used to do so with no log, no artifact and no trace. `titled_block`
    already logged; this puts it on the ticket.
    """
    if not truncations:
        return
    detail = "\n".join(f" - {record.describe()}" for record in truncations)
    _attach(
        session,
        ticket,
        run,
        title=f"{TRUNCATED_TITLE} — {run.stage_key or run.agent_id}",
        message=(
            "This run's prompt exceeded its size caps and was cut before the "
            f"agent saw it:\n{detail}\n\n"
            "The agent was judged on instructions it did not fully receive. Cuts "
            "are made at a section boundary, so what arrived is whole sections — "
            "but the dropped ones are gone. Shorten the source document or raise "
            "the cap."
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
