"""The block one review lane reads, rendered from the catalog.

Pure: a lane, the changed paths (or `None` for unknown) and a checkout. No
session, no subprocess — the negative list is DECLARED, so nothing here runs
`workspace-gates.sh`. A prompt build that shelled out to the dispatcher would
pay for a bash process on four lanes every review round and fail outright
wherever the dispatcher is unavailable; the live gate list belongs to the drift
check, which runs at pre-commit.

Four things the wording carries, each because its absence is the defect:

- the budget, quoted through `{{lg:threshold:…}}` so the number has one home,
  and said to be an instruction rather than a bound while nothing enforces it;
- both silence headings, always, even when a lane's list is empty — an empty
  COVERAGE section with no line under it reads as "nothing is gated";
- the bottom severity row's rule in words, because "omit Low" alone is exactly
  what a Low re-framed as a Medium walks through;
- every gate row's `does_not_cover`, because a row that names only what its
  gate covers silences the waiver-truth finding the repo grades Critical.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.review_directive import catalog as cat
from loregarden.services.review_directive.inventory import origins_for_workspace
from loregarden.services.review_directive.routing import applicable_risks, describe_touched
from loregarden.services.thresholds.interpolate import PLACEHOLDER_PREFIX

BUDGET_HEADING = "### The budget for this round"
COVERAGE_HEADING = "### Do not report — a deterministic gate already asserts this"
SCOPE_HEADING = "### Do not report — scope division, not a coverage claim"
SEVERITY_HEADING = "### Severity, and what each tier is reported as"
RISK_HEADING = "### Read these first — the risks this diff carries"

_BUDGET_PLACEHOLDER = f"{PLACEHOLDER_PREFIX}REVIEW_FINDING_BUDGET_PER_LANE}}}}"

_UNKNOWN_PATHS = (
    "This ticket's runs recorded no changed paths, so every risk class is listed "
    "unfiltered. Nothing was filtered out; nothing was known."
)


def _budget_section() -> list[str]:
    return [
        BUDGET_HEADING,
        "",
        f"You have {_BUDGET_PLACEHOLDER} findings this round, for this lane. A finding "
        "spent on something a named gate below already asserts costs a real finding: it "
        "is not a free extra, it is the one you did not have left for the defect nobody "
        "else can see.",
        "",
        "Nothing enforces this yet — it is an instruction, not a bound. Spending past it "
        "is visible to the person reading your report.",
    ]


def _gate_rows(lane: str, origins) -> list[str]:
    rows = [row for row in cat.gates_for_lane(lane) if row.origin in origins]
    lines = [COVERAGE_HEADING, ""]
    if not rows:
        lines.append(
            f"This list is empty for `{lane}`: no gate in the catalog claims this lane's "
            "subject matter. That is not a claim that nothing is gated — read the risk "
            "classes below."
        )
        return lines
    lines.append(
        "Each gate below already fails the commit on what it covers. What it does not "
        "is still yours."
    )
    lines.append("")
    lines += [
        f"- `{row.script}` — asserts {row.covers}. Does not assert: {row.does_not_cover}."
        for row in rows
    ]
    return lines


def _scope_rows() -> list[str]:
    rows = [row for row in cat.SCOPE_EXCLUSIONS if row.reason is cat.SilenceReason.SCOPE]
    lines = [SCOPE_HEADING, ""]
    if not rows:
        lines.append("This list is empty: every exclusion for this lane is a coverage claim.")
        return lines
    lines.append("No gate asserts these. Someone else owns them, and each entry says who.")
    lines.append("")
    lines += [f"- {row.subject} — owned by {row.authority}. {row.note}".rstrip() for row in rows]
    return lines


def _severity_table() -> list[str]:
    lines = [SEVERITY_HEADING, "", "| Tier | Reported as | Rule |", "|---|---|---|"]
    for row in cat.SEVERITY_TABLE:
        shape = (
            f"`blocking: {str(row.blocking).lower()}` with "
            + ", ".join(f"`{name}`" for name in row.report_fields)
            if row.report_fields
            else "**not reported at all**"
        )
        lines.append(f"| {row.repo_tier} | {shape} | {row.rule} |")
    return lines


def _risk_section(lane: str, changed_paths: set[str] | None, repo_root: Path) -> list[str]:
    routing = applicable_risks(changed_paths, repo_root, lane=lane)
    lines = [RISK_HEADING, ""]
    if routing.unknown:
        lines.append(_UNKNOWN_PATHS)
    for risk in routing.matched:
        lines.append(
            f"- **{risk.name}** — read `{risk.authority}` first. A gate cannot see this: "
            f"{risk.why_a_machine_cannot_see_it}. In this diff: "
            f"{describe_touched(routing.touched[risk.name])}"
        )
    if routing.map_rows:
        lines.append("")
        lines.append("AGENTS.md §WHERE TO LOOK, for the modules this diff touches:")
        lines += [
            f"- {entry.task}: " + ", ".join(f"`{path}`" for path in entry.paths)
            for entry in routing.map_rows
        ]
    if routing.unmatched:
        lines.append("")
        lines.append(
            "Declared for this lane, not matched by this diff (a trigger list is a "
            "judgment call, so nothing is dropped): "
            + "; ".join(f"{risk.name} (`{risk.authority}`)" for risk in routing.unmatched)
        )
    return lines


def review_directive_block(
    lane: str,
    changed_paths: set[str] | None,
    repo_root: Path,
    *,
    workspace_slug: str = "loregarden",
) -> str:
    """What `lane` is told not to report, what to report, and what to read first.

    Never empty: a lane the catalog declares no gate for still gets the severity
    table and the risk index, because `titled_block` renders nothing for an empty
    body and the absence would then have no heading to notice it by.
    """
    origins = origins_for_workspace(workspace_slug)
    sections = [
        _budget_section(),
        _gate_rows(lane, origins),
        _scope_rows(),
        _severity_table(),
        _risk_section(lane, changed_paths, repo_root),
    ]
    return "\n\n".join("\n".join(section) for section in sections)


__all__ = [
    "BUDGET_HEADING",
    "COVERAGE_HEADING",
    "RISK_HEADING",
    "SCOPE_HEADING",
    "SEVERITY_HEADING",
    "review_directive_block",
]
