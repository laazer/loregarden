"""The "PR fix coverage" check, run as a verification command against a candidate tree.

A bug's fix coverage names an invariant and a prevention test, and the spec
stage records them before either is written (`services.fix_coverage`), so the
names are only claims until something reads the tree that holds the work. That
was the PR check alone, in CI, once the tree was published and queued:
lg-milestone-that-3250's record named `stale_ticket_checkouts` while the
invariant it registered is `checkouts_follow_their_branch`, and the tree's PR
(#1326) failed its merge-queue run on it after every ticket in it was done.

So the verification that already runs a landing's and a publish's candidate
(`land_verification`) runs the check too, against the candidate's own copy of
the script, the same file CI runs. A finding is then a FAILED verdict the
ticket's repair turn can take, on the landing that introduced it.

What the check FOUND is read back here too (lg-carry-product-3506): one parser,
beside the command that produced the output, so the landing's blocking-issue
line, the publish card and the repair brief all name the same three facts — the
ticket that owes the fix, the field of its record and the value that no longer
resolves — without a second reader of the same sentence.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

#: The check, relative to a checkout root, as `.github/workflows` runs it.
CHECK_SCRIPT = Path(".github") / "scripts" / "pr_fix_coverage_check.py"

#: The body file the command reads, written into the verification's own holder.
BODY_FILE = "fix-coverage-body.md"


def coverage_check_command(tree: Path, scratch: Path, *, title: str, body: str) -> str:
    """The check over ``tree`` as one verify command, or "" when there is nothing to prove.

    Nothing to prove is a body with no fix-coverage section in it (no bug, or a
    title the check would not read as a fix), or a tree with no copy of the
    script: a workspace that is not loregarden has no such check, and running
    none there is its configuration, not a failure.
    """
    if not body.strip() or not (tree / CHECK_SCRIPT).is_file():
        return ""
    body_file = scratch / BODY_FILE
    body_file.write_text(body, encoding="utf-8")
    return shlex.join(
        [
            sys.executable,
            str(CHECK_SCRIPT),
            "--title",
            title,
            "--body",
            str(body_file),
            "--root",
            ".",
        ]
    )


#: One `::error::` line of the check, as `pr_fix_coverage_check.main` prints it:
#: the `#### <external id>: <title>` block label, then the finding.
_PROBLEM = re.compile(r"^::error::(?P<label>[a-z][\w.-]*): (?P<rest>.+)$", re.MULTILINE)
#: The finding itself, for the two fields that name something in the checkout.
#: Every shape the check emits for them continues ", which …" or ", and …", so
#: the value ends where that does.
_NAMES = re.compile(r"'(?P<field>Prevention|Re-entry)' names (?P<value>.+?)(?=, which |, and )")


@dataclass(frozen=True)
class StaleRecord:
    """One done ticket's fix-coverage reference that no longer resolves."""

    external_id: str
    #: ``Prevention`` or ``Re-entry``, as the PR section labels it.
    field: str
    #: The value the record names, quoted back verbatim.
    value: str

    @property
    def short_value(self) -> str:
        """The value without its path, for the 200-character blocking-issue line."""
        return self.value.rsplit("::", 1)[-1].strip('`"')


@dataclass(frozen=True)
class FixCoverageRefusal:
    """Why a publish was refused, in the terms a person can act on.

    ``unattributable`` carries the check's own words when nothing in its output
    could be read as a ticket, field and value. It is never silently empty
    alongside empty ``records``: falling back to the branch-and-sha line is the
    state this ticket exists to end, worn as the fix's error path.
    """

    records: tuple[StaleRecord, ...] = ()
    unattributable: str = ""

    @property
    def named(self) -> tuple[StaleRecord, ...]:
        """The records the card names, ordered by owning external id."""
        return tuple(sorted(self.records, key=lambda record: (record.external_id, record.field)))

    @property
    def fingerprint(self) -> str:
        """What makes two refusals the same refusal — never their rendered text.

        The ten cards of 2026-12-24 were all byte-distinct, because the cut sha
        and the host reading vary, which is exactly why the existing
        `card.impact != impact` check never fired.
        """
        return json.dumps(
            {
                "records": [[r.external_id, r.field, r.value] for r in self.named],
                "unattributable": self.unattributable,
            },
            sort_keys=True,
        )


def stale_records(output: str) -> FixCoverageRefusal:
    """What the check's output says is stale, read once.

    Never an empty refusal where the check refused: a finding nothing here could
    attribute comes back as ``unattributable`` carrying the check's own words, so
    a reader can say so explicitly instead of falling back to a branch-and-sha
    line that names nobody.
    """
    records: list[StaleRecord] = []
    for problem in _PROBLEM.finditer(output):
        named = _NAMES.search(problem["rest"])
        if named is None:
            continue
        record = StaleRecord(
            external_id=problem["label"], field=named["field"], value=named["value"].strip()
        )
        if record not in records:
            records.append(record)
    if records:
        return FixCoverageRefusal(records=tuple(records))
    return FixCoverageRefusal(unattributable=_first_error(output))


def _first_error(output: str) -> str:
    for line in output.splitlines():
        if line.startswith("::error::"):
            return line.strip()
    return "the fix-coverage check refused the cut and said nothing this could read"


def blocking_issue_line(refusal: FixCoverageRefusal | None) -> str:
    """The refusal inside `BLOCKING_ISSUE_INLINE_LIMIT`, still naming three facts.

    The 200 bounds the blocking-issue message, and past it
    `record_blocking_issue` replaces the WHOLE message with a sentence naming
    nothing. The CARD is not built to this budget (D2) — live publish impacts run
    342-3562 characters — and inheriting it is what cut the 14:20 card's one
    informative line mid-word.
    """
    if refusal is None or not refusal.named:
        return "Stale fix coverage: the refusal names no ticket, field or value."
    first = refusal.named[0]
    more = len(refusal.named) - 1
    line = (
        f"Stale fix coverage: {first.external_id} {first.field} names "
        f"{first.short_value}, gone from the checkout."
    )
    if more:
        line += f" +{more} more."
    return line[:200]
