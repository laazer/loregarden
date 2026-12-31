"""A rule's check as the Rules tab shows it: what it does, where it does not hold, what broke it."""

from __future__ import annotations

from textwrap import shorten

from loregarden.agents.cli_hook_settings import STASH_GUARD_UNSUPPORTED
from loregarden.models.domain import CliAdapter
from loregarden.models.domain.agent_rules_tables import (
    AgentRuleCheck,
    RuleBreakAction,
    RuleCheckKind,
)
from loregarden.services.agent_rules.check_match import broken_by
from loregarden.services.agent_rules.check_spec import CheckSpec
from loregarden.services.agent_rules.checks import spec_of
from loregarden.services.agent_rules.matcher import MatchRead
from loregarden.services.agent_rules.past_runs import JudgedRun
from pydantic import BaseModel, Field, ValidationError

STOPPED_BY_CHECK = {
    RuleBreakAction.SEND_BACK: "Sent back to the agent",
    RuleBreakAction.REFUSE: "Refused before it runs",
    RuleBreakAction.ASK: "Asks you",
    RuleBreakAction.RECORD: "Nothing: recorded only",
}
UNREADABLE = "Check cannot be read"

#: Every adapter whose shell no hook reaches, by the same table the built-in
#: shell guards answer from.
UNHOOKED_SHELLS = {adapter: why for adapter, why in STASH_GUARD_UNSUPPORTED.items() if why}
CHAT = "chat"
_NO_STAGE = "A chat turn has no stage to send back or hold. A break is only counted."


class CheckGap(BaseModel):
    adapter: str
    reason: str


class RuleCheckView(BaseModel):
    enabled: bool
    every_agent: bool
    kind: str
    patterns: list[str] = Field(default_factory=list)
    exceptions: list[str] = Field(default_factory=list)
    on_break: str
    problem: str = ""


def read_check(check: AgentRuleCheck) -> tuple[RuleCheckView, CheckSpec | None]:
    view = RuleCheckView(
        enabled=check.enabled,
        every_agent=not check.agent_slug,
        kind=check.kind,
        on_break=check.on_break,
    )
    try:
        spec = spec_of(check)
    except ValidationError as exc:
        view.problem = f"This check cannot be read: {exc.errors()[0]['msg']}"
        return view, None
    view.patterns, view.exceptions = spec.patterns, spec.exceptions
    return view, spec


def check_gaps(kind: RuleCheckKind, *, chats: bool, in_chain: list[CliAdapter]) -> list[CheckGap]:
    """Where a check of ``kind`` does not hold.

    Codex is named whether or not it is in the fallback chain now: the check
    outlives the chain it was written under.
    """
    if kind is RuleCheckKind.COMMANDS:
        return [
            CheckGap(adapter=adapter.value, reason=f"{why}. A break there is still counted.")
            for adapter, why in UNHOOKED_SHELLS.items()
            if adapter is CliAdapter.CODEX or adapter in in_chain
        ]
    return [CheckGap(adapter=CHAT, reason=_NO_STAGE)] if chats else []


def what_broke(spec: CheckSpec, run: JudgedRun, read: MatchRead) -> str:
    """One line on how ``run`` broke the check."""
    return told(spec, run, broken_by(spec, run, read) or [""], read)


def told(spec: CheckSpec, run: JudgedRun, broken: list[str], read: MatchRead) -> str:
    """The same line, for a caller that has what broke it in hand."""
    first = broken[0]
    more = f" and {len(broken) - 1} more" if len(broken) > 1 else ""
    if spec.kind is RuleCheckKind.FILES:
        return f"Changed {first}{more}"
    if spec.kind is RuleCheckKind.REQUIRED_TOOL:
        return f"Did not call {first}{more}"
    facts = read.facts(run)
    refused = facts is not None and facts.stopped_by_check
    # A command's message can run to a page; the page it is shown on links the run.
    ran = shorten(first, 160, placeholder="…")
    return f"{'Was refused' if refused else 'Ran'} {ran}{more}"
