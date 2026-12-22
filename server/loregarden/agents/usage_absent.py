"""Stamp NOT_RUN / INTERRUPTED on settles that have no usage figures.

Kept apart from ``agents.executors.run_evidence`` so callers like
``orchestration.complete_run`` and ``integration_merge_agent`` can import it
without closing a cycle through git → ticket_worktree → merge agent
(lg-cycles-one-2849). ``record_usage`` stays in run_evidence beside the other
post-dispatch writers.
"""

from __future__ import annotations

from loregarden.dot_line import OUT, SYS, THINK, TOOL
from loregarden.models.domain import AgentRun, RunLogLine, RunStatus, RunUsageStatus
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from sqlmodel import Session, and_, col, or_, select

#: Statuses that say why a settle had no figures. ``mark_usage_absent`` accepts
#: only these — MEASURED/UNAVAILABLE/UNSUPPORTED come from ``record_usage``.
#: ``NO_TURN`` is the third: a lane that settles a run it never meant to spend a
#: turn on (the integration merge lane's own `git merge`, a stubbed profile)
#: stamps it in `integration_merge_agent._finish_run`, and it belongs here for
#: the same reason as the other two — `test_run_usage_recording` enumerates
#: every module that assigns `usage_status` and allows only these writers, so a
#: status with no writer here is a status written behind the census's back
#: (lg-milestone-that-1428).
_ABSENT_USAGE_STATUSES = frozenset(
    {RunUsageStatus.NOT_RUN, RunUsageStatus.INTERRUPTED, RunUsageStatus.NO_TURN}
)


#: Log tags only an agent's own stream produces. `SYS` is not one: the control
#: plane writes it too, while a run waits for capacity.
_AGENT_TAGS = (TOOL.name, OUT.name, THINK.name)
#: The `SYS` lines a CLI's opening frame becomes (`run_log_stream`).
_SESSION_OPENED = ("session init%", "codex thread%")


def _log_shows_an_agent(session: Session, run: AgentRun) -> bool:
    """Whether the run's streamed log holds a line only a live agent writes."""
    return (
        session.exec(
            select(RunLogLine.id)
            .where(
                RunLogLine.run_id == run.id,
                or_(
                    col(RunLogLine.tag).in_(_AGENT_TAGS),
                    and_(
                        RunLogLine.tag == SYS.name,
                        or_(*(col(RunLogLine.text).like(opened) for opened in _SESSION_OPENED)),
                    ),
                ),
            )
            .limit(1)
        ).first()
        is not None
    )


def run_has_cli_evidence(session: Session, run: AgentRun) -> bool:
    """Whether a CLI turn was live (or reported) for this run.

    A never-spawned settle must not be labelled INTERRUPTED. Pid, harness,
    awaiting-permission, or non-empty stdout already on the row are the signals
    that survive a reaper that never saw the process exit (lg-cycles-one-2849).

    The streamed log is the one a merge turn has: its reply reaches `stdout` only
    when it ends, and it records no pid. Without it a turn a reload killed after
    six log lines of work read NOT_RUN (run_6b5c34, 2026-12-08). `agent_pid` is
    not read: a wrapper's pid says a process started, not that an agent did.
    """
    if run.handoff_pid is not None:
        return True
    if run.external_harness is not None:
        return True
    if run.status is RunStatus.AWAITING_PERMISSION:
        return True
    if (run.stdout or "").strip():
        return True
    return _log_shows_an_agent(session, run)


def mark_usage_absent(session: Session, run: AgentRun, *, why: RunUsageStatus) -> None:
    """Stamp NOT_RUN, INTERRUPTED or NO_TURN on a settle that has no figures, and commit.

    The only writer of those statuses. Callers that parse a CLI transcript
    use ``record_usage`` instead; inventing a third absent status here is how
    UNKNOWN re-enters under a new name.
    """
    _stamp_usage_absent(session, run, why=why)
    session.commit()


def _stamp_usage_absent(session: Session, run: AgentRun, *, why: RunUsageStatus) -> None:
    """`mark_usage_absent` without the commit: the stamp joins the caller's transaction."""
    if why not in _ABSENT_USAGE_STATUSES:
        raise ValueError(
            f"mark_usage_absent only accepts NOT_RUN, INTERRUPTED or NO_TURN, got {why!r}"
        )
    run.usage_status = why
    session.add(run)


def mark_interrupted_usage_if_cli_evidence(session: Session, run: AgentRun) -> None:
    """Before an interrupt settle: INTERRUPTED when a CLI was live, else leave UNKNOWN.

    Leaving UNKNOWN lets ``complete_run``'s NOT_RUN backstop classify a
    never-spawned row. Paths that do not go through ``complete_run`` should call
    ``ensure_terminal_usage_status`` instead.
    """
    if run.usage_status is not RunUsageStatus.UNKNOWN:
        return
    if run_has_cli_evidence(session, run):
        mark_usage_absent(session, run, why=RunUsageStatus.INTERRUPTED)


def ensure_terminal_usage_status(
    session: Session, run: AgentRun, *, interrupted: bool = False
) -> None:
    """Close UNKNOWN on a settle that does not go through ``complete_run``.

    Interrupt reapers that use ``run_state.fail_run_in_place`` pass ``interrupted=True``
    so a live CLI becomes INTERRUPTED and a never-spawned row becomes NOT_RUN.
    """
    if run.usage_status is not RunUsageStatus.UNKNOWN:
        return
    if interrupted and run_has_cli_evidence(session, run):
        mark_usage_absent(session, run, why=RunUsageStatus.INTERRUPTED)
        return
    mark_usage_absent(session, run, why=RunUsageStatus.NOT_RUN)


def backstop_unknown_as_not_run(session: Session, run: AgentRun, *, status: RunStatus) -> None:
    """``complete_run`` backstop: terminal + still UNKNOWN → NOT_RUN.

    Spawned paths record before ``complete_run``; never-spawned settles
    (sibling overlap, checkout, capacity) land here still UNKNOWN.
    Interrupt reapers mark INTERRUPTED themselves when CLI-evidence is present.

    Does not commit. ``complete_run`` calls this between its status claim and the
    commit that writes the run's stderr, finish time and failure kind; a commit
    here made the claim durable on its own, so a process killed in between left a
    final run with none of those (lg-workflow-integrity-3272).
    """
    if status not in TERMINAL_RUN_STATUSES:
        return
    if run.usage_status is not RunUsageStatus.UNKNOWN:
        return
    _stamp_usage_absent(session, run, why=RunUsageStatus.NOT_RUN)
