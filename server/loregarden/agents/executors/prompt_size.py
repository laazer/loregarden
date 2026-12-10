"""Record how large a rendered stage prompt was.

Its own module rather than a method on `CliAgentExecutor`, which sits at the
1000-line class cap: a helper method here costs the class ~30 lines it does not
have, and the gate is right that a service that size should be shedding code
rather than growing it.

WHY THIS IS NOT INSIDE `_build_prompt`, which is where it obviously belongs.
That function is a pure function of its inputs, and several suites call it with
an `AgentRun` that was never added to a session. Committing there fails their
foreign keys. Merely SETTING the attribute there is worse: mutating an attached
ORM object marks the session dirty, so the next autoflush persists it anyway —
which surfaced as "database is locked", a lost telemetry row, and a 0.6s -> 32.6s
slowdown, none of which resembles "someone set an integer". The dispatch path
owns the run's lifecycle, so the dispatch path records it.
"""

from __future__ import annotations

from loregarden.agents.prompt_blocks import PromptTruncation
from loregarden.models.domain import AgentRun, Ticket
from loregarden.models.domain.enums import ArtifactKind
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from sqlmodel import Session


def record_prompt_size(session: Session, run: AgentRun, prompt: str) -> None:
    """Store the rendered prompt's length on the run.

    Chars, not tokens: exact and free, where a token count would be a second
    estimate of something the provider already reports on the same row. Its value
    comes from being read next to `cache_read_tokens` — the invariant boilerplate
    at the front of a stage prompt IS the cache prefix, so "large" and
    "expensive" are different claims. See lg-workflow-integrity-498.
    """
    run.prompt_chars = len(prompt)
    session.add(run)
    session.commit()


def report_prompt_truncations(
    session: Session, ticket: Ticket, run: AgentRun, truncations: list[PromptTruncation]
) -> None:
    """Say out loud that an agent was handed less than the prompt intended.

    A cap that bites removes instructions the agent is then judged against,
    and it used to do so with no log, no artifact and no trace — the
    gatekeeper agent lost its entire approve/reject contract this way and
    the run looked normal (lg-workflow-integrity-91). `titled_block` already
    logged; this puts it where an operator reviewing the ticket will find
    it.
    """
    if not truncations:
        return
    detail = "\n".join(f" - {record.describe()}" for record in truncations)
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.ERROR,
        title=f"Prompt truncated — {run.stage_key or run.agent_id}",
        content={
            "message": (
                "This run's prompt exceeded its size caps and was cut before the "
                f"agent saw it:\n{detail}\n\n"
                "The agent was judged on instructions it did not fully receive. Cuts "
                "are made at a section boundary, so what arrived is whole sections — "
                "but the dropped ones are gone. Shorten the source document or raise "
                "the cap."
            ),
            "run_code": run.run_code,
            "agent_id": run.agent_id,
            "stage_key": run.stage_key or "",
            "command": "",
        },
        run_id=run.id,
    )
