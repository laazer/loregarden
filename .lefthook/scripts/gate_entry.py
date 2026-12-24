"""How a gate runs and how it reports: its `main`, and its verdict.

Every gate in this directory parsed its argv, ran its check, turned an
`UnexaminableError` into exit 1, and printed a pass line or its findings under
a headline, each in its own copy. The clone gate found those copies; this is
their one home. What a gate owns is what it grades and what it finds.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from precommit_git_diff import (
    GateFileSelector,
    GateInvocation,
    UnexaminableError,
    parse_gate_argv,
)

#: sysexits EX_UNAVAILABLE: this gate could not run. `workspace-gates.sh` and
#: `gate_runner` route it to a person, not to the agent whose code is graded.
EX_UNAVAILABLE = 69


def run_gate(
    argv: Sequence[str],
    check: Callable[[GateInvocation], int],
    *,
    suffix: str = ".py",
    unavailable: tuple[type[Exception], ...] = (),
) -> int:
    """A gate's whole `main`: parse the argv, run ``check``, and exit honestly.

    One handler for the one invariant: a scope this run could not resolve, and
    a file it could not read, are both things it did not examine, and neither
    may leave by the success exit. An ``unavailable`` error (a tool the gate
    needs is missing) exits 69 instead, naming what is missing.
    """
    invocation = parse_gate_argv(argv, suffix=suffix)
    try:
        return check(invocation)
    except UnexaminableError as exc:
        print(f"{invocation.label}: cannot determine what to examine: {exc}")
        return 1
    except unavailable as exc:
        print(f"{invocation.label}: could not run: {exc}")
        return EX_UNAVAILABLE


def report_findings(
    label: str,
    failures: Sequence[str],
    *,
    passed: str,
    headline: str,
    why: str,
    help_text: str = "",
) -> int:
    """A gate's verdict: its pass line, or each finding under a headline and why."""
    if not failures:
        print(f"{label}: {passed}")
        return 0
    print(f"{label}: ❌ {headline}")
    print(f"   {why}")
    print()
    for failure in failures:
        print(failure)
    if help_text:
        print(help_text)
    return 1


Located = Callable[[Path, Optional[Path]], Iterable[tuple[int, int, str]]]


@dataclass(frozen=True)
class LineGate:
    """A gate that fails on findings in the lines a change touched.

    The rule is "don't add another", not "fix the tree on sight": a gate that
    blocks on debt the author never wrote teaches waiving by reflex. What a
    gate owns is which files it grades (``select``), what it finds in one
    (``located``: ``(start, end, message)``), and its words.
    """

    select: GateFileSelector
    located: Located
    passed: str
    headline: str
    why: str
    help_text: str = ""

    def main(self, argv: Sequence[str]) -> int:
        return run_gate(argv, self.check)

    def check(self, invocation: GateInvocation) -> int:
        run = invocation.scope(self.select)
        if not run.files:
            # The count already said zero; a pass line would be a success claim
            # about nothing examined.
            return 0
        return report_findings(
            invocation.label,
            run.touched_findings(self.located),
            passed=self.passed,
            headline=self.headline,
            why=self.why,
            help_text=self.help_text,
        )
