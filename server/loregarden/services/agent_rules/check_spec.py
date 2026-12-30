"""What one check says, how it is validated, and which paths a files check covers.

`matcher` counts with it, `checks` stores and hands it to a run, and
`runs/run_rule_check_settlement` settles with it: one reading, three uses.
"""

from __future__ import annotations

import posixpath

from loregarden.agents.rule_command_guard import pattern_problem
from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain.agent_rules_tables import RuleBreakAction, RuleCheckKind
from loregarden.testing.lefthook_config import matches_glob
from pydantic import BaseModel, Field


class RuleCheckInvalid(ValueError):  # noqa: N818 — reads as the condition
    """A check that cannot be saved, and the form field that says why."""

    def __init__(self, field: str, message: str, *, rule_id: str = "") -> None:
        super().__init__(message)
        self.payload = {"field": field, "message": message}
        if rule_id:
            self.payload["rule_id"] = rule_id  # the rule that is in the way


class CheckSpec(BaseModel):
    kind: RuleCheckKind
    patterns: list[str] = Field(min_length=1)
    exceptions: list[str] = Field(default_factory=list)
    on_break: RuleBreakAction


_EMPTY = {
    RuleCheckKind.FILES: "Name the files.",
    RuleCheckKind.COMMANDS: "Name a command.",
    RuleCheckKind.REQUIRED_TOOL: "Name a tool.",
}


def _lines(values: list[str]) -> list[str]:
    return list(dict.fromkeys(line for value in values if (line := value.strip())))


def _path_problem(pattern: str) -> str:
    if pattern.startswith(("/", "~")) or ".." in pattern.split("/"):
        return f"“{pattern}” is not inside the repository. Start from its top folder."
    try:
        covers(pattern, "probe")
    except ValueError:
        return f"“{pattern}” has a brace that is not closed."
    return ""


def _tool_problem(name: str) -> str:
    # A name nothing carries would send every run back.
    if name in {tool.value for tool in McpTool}:
        return ""
    return f"There is no tool named “{name}”. Use a Loregarden tool's full name."


_PROBLEMS = {
    RuleCheckKind.FILES: _path_problem,
    RuleCheckKind.COMMANDS: pattern_problem,
    RuleCheckKind.REQUIRED_TOOL: _tool_problem,
}


def checked_spec(
    kind: RuleCheckKind,
    patterns: list[str],
    exceptions: list[str],
    on_break: RuleBreakAction,
) -> CheckSpec:
    """The check these fields describe, or `RuleCheckInvalid` naming the one at fault."""
    patterns = _lines(patterns)
    exceptions = _lines(exceptions) if kind is RuleCheckKind.FILES else []
    if not patterns:
        raise RuleCheckInvalid("patterns", _EMPTY[kind])
    for field, lines in (("patterns", patterns), ("exceptions", exceptions)):
        for line in lines:
            problem = _PROBLEMS[kind](line)
            if problem:
                raise RuleCheckInvalid(field, problem)
    refused = (
        RuleBreakAction.SEND_BACK if kind is RuleCheckKind.COMMANDS else RuleBreakAction.REFUSE
    )
    if on_break is refused:
        raise RuleCheckInvalid("on_break", "Choose what happens when it breaks the rule.")
    return CheckSpec(kind=kind, patterns=patterns, exceptions=exceptions, on_break=on_break)


def covers(pattern: str, path: str) -> bool:
    """Whether ``pattern`` names ``path``: the file, or a folder it is in.

    With no `/` before its end the pattern holds at any depth, as in `.gitignore`.
    """
    pattern = pattern.removeprefix("./").rstrip("/")
    if "/" not in pattern:
        return any(matches_glob(pattern, part) for part in path.split("/"))
    while path:
        if matches_glob(pattern, path):
            return True
        path = posixpath.dirname(path)
    return False


def forbidden(spec: CheckSpec, paths: list[str]) -> list[str]:
    """The ``paths`` a files check says the run may not change."""
    return [
        path
        for path in paths
        if any(covers(pattern, path) for pattern in spec.patterns)
        and not any(covers(pattern, path) for pattern in spec.exceptions)
    ]
