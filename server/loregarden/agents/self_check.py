"""An implementer answers for each criterion before it hands over, on what reviewers send back.

Verify and review sent the implement stage back 140 times in the 30 days to 2026-12-30.
Read one by one, the reasons repeat: code only its own test calls, half of a criterion,
one of several call sites changed, a fixture where the live data differs, a test or
command that fails as written. Each is something the implementer could have looked for
in the run that wrote the code, for a fraction of the reviewer round plus the re-run.

So its pass carries a `self_check` entry per acceptance criterion. The prompt asks for
it up front (`build_self_check_context`) and the stage-report `Stop` hook sends a pass
without it back while the turn is open (`self_check_refusal`). It checks that each
criterion was answered, not that the answer is right: judging that stays the reviewers'.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.agents.registry import IMPLEMENTER_AGENTS
from loregarden.agents.stage_report_criteria import THEN, ledger
from loregarden.models.domain import AgentRun, Ticket
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.stages.stage_report import StageReport

HEADING = "## Check your own work before you report"

_FORMAT = (
    '`"self_check": [{"criterion": 1, "reached_from": "…", "siblings": "…", "checked": "…"}]`, '
    "one entry per numbered criterion, no field blank:\n"
    "- `reached_from`: the route, screen or caller that uses this code in the product. A "
    "function only its own test calls is not built. Name any part of the criterion, or of a "
    "design decision it cites, that is not there yet, and build it.\n"
    "- `siblings`: the other places the same change belongs, and that you made it there: every "
    "call site, view, transport (MCP and REST), adapter and platform. Say what you searched for.\n"
    "- `checked`: what you ran and what came back, on real data and not only a fixture you "
    "wrote. Run new tests on their own as well as with their neighbours, and any command you "
    "documented exactly as written.\n"
    'If a criterion belongs to another implementer\'s half, write "not mine" and who has it.'
)
_INTRO = (
    "Review and verify send work back mostly for what these questions find. Go through the "
    "criteria against your diff (`git diff` from the branch's base, plus what is uncommitted) "
    "as a reviewer would, fix what you find, then put the answers in your report. A `pass` "
    "without them does not end your turn. On a rework round, ask `siblings` of the finding too."
)


def _numbered(criteria: list[str]) -> str:
    return "\n".join(f"{number}. {text}" for number, text in enumerate(criteria, start=1))


def build_self_check_context(ticket: Ticket, run: AgentRun) -> str:
    """The block for ``run``, or "" for an agent or a ticket it does not apply to."""
    criteria = load_criteria(ticket.acceptance_criteria_json)
    if run.agent_id not in IMPLEMENTER_AGENTS or not criteria:
        return ""
    return f"{_INTRO}\n\n{_numbered(criteria)}\n\nThe field: {_FORMAT}"


def self_check_refusal(db_path: Path, run_id: str, report: StageReport) -> str | None:
    """Why run ``run_id``'s pass cannot end the turn, or None when it can."""
    with ledger(db_path, run_id) as (_, run, ticket):
        if run.agent_id not in IMPLEMENTER_AGENTS:
            return None
        criteria = load_criteria(ticket.acceptance_criteria_json)
    answered = {entry.criterion for entry in report.self_check}
    missing = [
        f"{number}. {text}"
        for number, text in enumerate(criteria, start=1)
        if number not in answered
    ]
    if not missing:
        return None
    return (
        "Your pass has no `self_check` answer for these criteria:\n"
        + "\n".join(missing)
        + "\n\nCheck your diff against each as a reviewer would, and fix what you find. Then add "
        f"to the report's JSON {_FORMAT}\n\nThen {THEN}."
    )
