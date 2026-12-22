#!/usr/bin/env python3
"""Keep the agent-rules files inside a byte budget.

`CLAUDE.md` and `AGENTS.md` are loaded before an agent reads its task, so every
run pays for every byte. They grew to 37 KB and 46 KB while nobody decided they
should: each addition was small, and nothing weighed the whole. This gate weighs
the whole file whenever a change touches one.

The numbers are this repository's own:

- `AGENTS.md`: Codex stops adding project instructions once the root file and any
  nested ones together reach `project_doc_max_bytes`, 32 KiB by default
  (https://developers.openai.com/codex/guides/agents-md). At 46 KB the end of the
  file reached no Codex run, and nothing said so. The root budget plus one nested
  budget stays under that limit.
- `CLAUDE.md`: no tool cuts it at this size, so the limit is its cost. The budget
  is what the file measured once its generated table and its restatements of
  gates were gone, with room for a rule or two; a new section displaces one.

There is no waiver. A budget someone can waive in the file it bounds is the
growth it exists to stop; moving the detail to its owner always works.

Usage: agent_rules_budget_check.py [files...] | --repo <root> --scope <scope> [--base <ref>]
"""

import sys
from collections.abc import Sequence
from pathlib import Path

_LEFTHOOK_SCRIPTS = Path(__file__).resolve().parent
if str(_LEFTHOOK_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_LEFTHOOK_SCRIPTS))

# Before any sibling import: on an interpreter older than 3.11 the gates raise at
# import time and exit 1, which reads as a finding. Refuse with EX_UNAVAILABLE.
from gate_python_guard import require_supported_python  # noqa: E402 - path set just above

require_supported_python(Path(__file__).name)

from precommit_git_diff import (  # noqa: E402 - sys.path is set up just above
    GateInvocation,
    UnexaminableError,
    parse_gate_argv,
    read_source_text,
    repo_relative_posix,
    resolve_gate_scope,
)

CLAUDE_MD_BUDGET_BYTES = 16_000
AGENTS_MD_BUDGET_BYTES = 26_000
#: A `CLAUDE.md` or `AGENTS.md` below the root, which an agent reads on top of it.
NESTED_RULES_BUDGET_BYTES = 5_000

#: The names a coding agent loads on its own.
RULES_FILES = frozenset({"CLAUDE.md", "AGENTS.md", "AGENTS.override.md"})

_ROOT_BUDGETS = {
    "CLAUDE.md": CLAUDE_MD_BUDGET_BYTES,
    "AGENTS.md": AGENTS_MD_BUDGET_BYTES,
    "AGENTS.override.md": AGENTS_MD_BUDGET_BYTES,
}

_HELP = """
💡 Fix: move the detail out, rather than raising the budget.

- A rule a check already asserts becomes one row naming that check (CLAUDE.md,
  "Rules a check enforces").
- Depth goes to the topic's owner document (CLAUDE.md, "Where the detail lives").
- A lesson from one session belongs in loregarden_append_learning,
  loregarden_append_checkpoint or the commit message, not here.

Say in the PR where each moved rule went.
"""


def budget_for(rel: str) -> int:
    """The bytes the rules file at repo-relative `rel` may hold."""
    return _ROOT_BUDGETS.get(rel, NESTED_RULES_BUDGET_BYTES)


def finding_for(rel: str, size: int) -> str | None:
    budget = budget_for(rel)
    if size <= budget:
        return None
    return f"{rel}: {size:,} bytes, budget {budget:,} ({size - budget:,} over)"


def _rules_files(repo: Path | None, candidates: Sequence[Path], discovered: bool) -> list[Path]:
    del repo, discovered  # Every rules file is in scope, wherever it sits.
    return [path for path in candidates if path.name in RULES_FILES]


def main(argv: list[str]) -> int:
    invocation = parse_gate_argv(argv, suffix=".md")
    try:
        return _check(invocation)
    except UnexaminableError as exc:
        # A scope this run could not resolve, or a file it could not read, is not clean.
        print(f"{invocation.label}: cannot determine what to examine: {exc}")
        return 1


def _check(invocation: GateInvocation) -> int:
    run = resolve_gate_scope(
        label=invocation.label,
        repo=invocation.repo,
        diff_scope=invocation.diff_scope,
        base_ref=invocation.base_ref,
        explicit_files=invocation.files,
        select=_rules_files,
    )
    findings = []
    for path in run.files:
        size = len(read_source_text(path, repo=run.repo).encode("utf-8"))
        finding = finding_for(repo_relative_posix(path, run.repo), size)
        if finding is not None:
            findings.append(finding)

    if not findings:
        print(f"{invocation.label}: agent rules budget check passed.")
        return 0

    print("❌ Agent rules file over its byte budget:")
    for finding in findings:
        print(f" - {finding}")
    print(_HELP)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
