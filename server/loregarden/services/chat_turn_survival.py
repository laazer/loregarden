"""Whether a pending chat turn's agent outlived the server that started it.

A chat turn's CLI is a plain child of this server, but nothing kills it when the
server goes down: `./scripts/reload-backend.sh` replaces the process, the child
is reparented, and it keeps making tool calls. The startup reapers
(`fail_interrupted_baxter_chat_turns`, `fail_interrupted_branch_triage_turns`)
used to settle every `pending` row with no liveness test, so a turn that was
still working was shown to the operator as interrupted, and
`loregarden_register_chat_wait` refused for the rest of it with
`no_in_flight_turn` — a push started in that turn became unwatchable
(lg-carry-product-3340).

The direction of the fail-closed is inherited from `process_identity.liveness`
and differs from `run_reattach`'s: a *reaper* must not settle a turn it cannot
prove is dead, so ALIVE and UNKNOWN are both spared. A turn spared on UNKNOWN is
not stranded — `chat_turn_liveness_invariant` asks again every reconcile pass
and settles it once `ps` answers that the pid is gone.

Sparing a live turn does NOT adopt it: no new server can read the pipes the old
one held, so `run_reattach` deliberately excludes chat-surface runs. What
survives is the row the agent's own MCP calls key on, which is all those calls
need.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import AgentRun, ProcessState
from loregarden.services.process_identity import liveness
from sqlmodel import Session

logger = logging.getLogger(__name__)


def turn_agent_is_gone(session: Session, run_id: str | None) -> bool:
    """True when this turn's recorded agent process is provably not running.

    A turn with no run, or a run with no recorded pid, reads as gone: that is
    every turn from before the pid was recorded and every read-only one-shot,
    which really does die with the server's thread.
    """
    if not run_id:
        return True
    run = session.get(AgentRun, run_id)
    if run is None:
        return True
    state = liveness(run.agent_pid, run.agent_pid_identity)
    if state is ProcessState.UNKNOWN:
        logger.warning(
            "Chat run %s (pid %s): could not tell whether its agent survived the restart; "
            "leaving the turn pending — the chat-turn liveness invariant will ask again",
            run.run_code,
            run.agent_pid,
        )
        return False
    return state is ProcessState.GONE
