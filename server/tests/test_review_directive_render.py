"""What a reviewer actually reads: the rendered block (R1.a, R2.a/b, R3.a/b, R4.b/c/d,
R5.a/b/c, R6.b, R9.d).

`review_directive_block(lane, changed_paths, repo_root)` is pure: a lane, a set of
changed paths (or `None` for unknown), and a checkout. No session, no subprocess —
which is itself asserted below, because a prompt build that shells out to
`workspace-gates.sh` pays for it on four lanes every review round.
"""

from __future__ import annotations

import re

import pytest
from loregarden.services.review_directive import catalog as cat
from loregarden.services.review_directive import render as rnd
from loregarden.services.review_directive import review_directive_block
from loregarden.services.thresholds.interpolate import (
    PLACEHOLDER_PREFIX,
    resolve_placeholders,
    unresolved_marker,
)
from tests.repo_paths import OWN_CHECKOUT_ROOT

# OWN_CHECKOUT_ROOT, not REPO_ROOT: every repo file read here — the catalog's
# threshold locator, `lefthook.yml`, `.lefthook/scripts/registry-checks.sh`,
# `code_review_rules_v1.md`, `CLAUDE.md` — is one THIS BRANCH adds or edits.
# Through REPO_ROOT a run that inherits `LOREGARDEN_REPO_ROOT` naming the
# primary checkout (the stage gates do, with cwd in the ticket's worktree)
# reads a tree without those edits, and the assertions fail on files that are
# present and correct beside them. See tests/repo_paths.py.


LANES = ("architecture_reviewer", "security_reviewer", "static_qa", "visual_qa")

#: A lane nothing in the catalog declares. R4.d's case: the COVERAGE list is
#: empty for it, and the heading must still render with a line saying so.
UNCLAIMED_LANE = "no_such_lane"

BUDGET_PLACEHOLDER = f"{PLACEHOLDER_PREFIX}REVIEW_FINDING_BUDGET_PER_LANE}}}}"

MIGRATION_PATH = "server/loregarden/db/versions/review_directive_in_roles.py"


@pytest.fixture(scope="module")
def blocks() -> dict[str, str]:
    """Every lane's block, rendered once. `changed_paths` is empty — a known,
    genuinely empty diff, which R5.c keeps distinct from `None`."""
    return {lane: review_directive_block(lane, set(), OWN_CHECKOUT_ROOT) for lane in LANES}


def _resolved(body: str) -> str:
    text, unresolved = resolve_placeholders(body, repo_root=OWN_CHECKOUT_ROOT)
    assert not unresolved, [item.describe() for item in unresolved]
    return text


# ---------------------------------------------------------------------------
# R1.a — the negative list is this lane's, rendered from the catalog.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lane", LANES)
def test_the_block_names_every_gate_declared_for_this_lane(blocks, lane):
    """R1.a, first half."""
    body = blocks[lane]
    mine = [row for row in cat.GATE_COVERAGE if lane in row.lanes]

    assert mine, f"the catalog declares no gate for {lane}"
    for row in mine:
        assert row.script in body, f"{row.script} is missing from {lane}'s block"


@pytest.mark.parametrize("lane", LANES)
def test_the_block_names_no_gate_the_catalog_excludes_from_this_lane(blocks, lane):
    """R1.a, second half — the one a "render everything" implementation fails.
    Telling the static_qa lane not to report what `ts_ux_states_check.cjs`
    covers silences a lane for a gate that never grades its files."""
    body = blocks[lane]
    theirs = {row.script for row in cat.GATE_COVERAGE if lane not in row.lanes}
    mine = {row.script for row in cat.GATE_COVERAGE if lane in row.lanes}

    for script in sorted(theirs - mine):
        assert script not in body, f"{script} is not {lane}'s gate but its block names it"


@pytest.mark.parametrize("lane", LANES)
def test_the_coverage_heading_says_a_deterministic_gate_already_asserts_it(blocks, lane):
    """R1/R4's COVERAGE heading. The wording carries the reason, which is the
    whole point of separating it from SCOPE."""
    assert rnd.COVERAGE_HEADING in blocks[lane]
    lowered = rnd.COVERAGE_HEADING.lower()
    assert "gate" in lowered and "assert" in lowered, rnd.COVERAGE_HEADING


def test_rendering_a_block_never_shells_out_to_the_gate_dispatcher(monkeypatch):
    """Not in the spec; the risk its design carries. The negative list is
    DECLARED, so the renderer reads the catalog — not `workspace-gates.sh`, which
    costs a bash subprocess per lane per round and makes a prompt build fail when
    the dispatcher is unavailable. The inventory belongs to the drift check only."""
    from loregarden.services import organization_gate_service as gates

    def boom() -> list[str]:
        raise gates.GateListError("not reachable from a prompt build")

    monkeypatch.setattr(gates, "list_gates", boom)

    body = review_directive_block("architecture_reviewer", set(), OWN_CHECKOUT_ROOT)

    assert body.strip()


# ---------------------------------------------------------------------------
# R2 — the budget, and what spending it on a covered item costs.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lane", LANES)
def test_the_block_states_the_budget_as_a_number_once_resolved(blocks, lane):
    """R2.a. The raw block carries the placeholder; `titled_block` resolves it
    before it measures the cap. Both halves are asserted, because a block that
    reaches the agent as `[unresolved threshold …]` satisfies neither."""
    body = blocks[lane]

    assert BUDGET_PLACEHOLDER in body, "the budget is not quoted through its threshold row"
    resolved = _resolved(body)
    assert str(cat.FINDING_BUDGET) in resolved
    assert unresolved_marker("REVIEW_FINDING_BUDGET_PER_LANE") not in resolved


@pytest.mark.parametrize("lane", LANES)
def test_no_budget_line_carries_the_number_as_a_literal(blocks, lane):
    """R2.c's "never as a literal in the text". The mutation: write `5` next to
    the placeholder, so both the placeholder test and the number test pass and
    the prose drifts the moment the threshold changes."""
    for line in blocks[lane].splitlines():
        if "budget" in line.lower():
            assert str(cat.FINDING_BUDGET) not in line, line


@pytest.mark.parametrize("lane", LANES)
def test_the_block_says_a_finding_spent_on_a_covered_item_costs_a_real_finding(blocks, lane):
    """R2.b. A tidiness framing ("please don't repeat the gates") is what the
    roles already say and is what this sentence replaces: the cost is the point."""
    body = blocks[lane].lower()

    assert "costs" in body or "cost" in body, "no cost framing in the block"
    assert "real finding" in body, body[:400]


@pytest.mark.parametrize("lane", LANES)
def test_the_block_says_the_budget_is_an_instruction_and_not_yet_a_bound(blocks, lane):
    """`out_of_scope` 1 and R2's own risk note: nothing enforces the budget until
    lg-code-knowledge-3505 lands. A block that reads as enforced is a claim the
    code does not keep."""
    body = blocks[lane].lower()

    assert "not enforced" in body or "instruction" in body, body[:400]


# ---------------------------------------------------------------------------
# R3 — the severity table, rendered.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lane", LANES)
def test_all_four_tiers_render_exactly_once_in_the_severity_table(blocks, lane):
    """R3.a. "Exactly once" matters: a tier rendered twice with two rules is two
    instructions, and the reviewer follows whichever it read last. Counted inside
    the table's own section, because a `does_not_cover` sentence may legitimately
    cite a grade (`code_review_rules_v1.md` grades a false `silent-ok:` Critical)
    and a whole-block count would then fail on correct prose."""
    body = blocks[lane]
    assert rnd.SEVERITY_HEADING in body, "the severity table has no heading of its own"
    table = body.split(rnd.SEVERITY_HEADING, 1)[1]
    table = re.split(r"\n#{2,4} ", table, maxsplit=1)[0]

    for row in cat.SEVERITY_TABLE:
        assert table.count(row.repo_tier) == 1, f"{row.repo_tier} x{table.count(row.repo_tier)}"


@pytest.mark.parametrize("lane", LANES)
def test_the_low_row_renders_its_rule_in_words_not_as_an_absence(blocks, lane):
    """R3.b. The defect this criterion names: "omit Low" leaves a Low reported as
    a Medium, which is a Low that cost a real finding and rejected nothing. The
    rule has to be printed, not implied by the tier's absence from the table."""
    body = blocks[lane]
    low = next(row for row in cat.SEVERITY_TABLE if not row.reported)

    assert low.rule in body, "the bottom row's rule is not in the rendered block"
    lowered = body.lower()
    assert "downgrade" in lowered
    assert "not reported" in lowered or "do not report" in lowered


@pytest.mark.parametrize("lane", LANES)
def test_a_blocking_rows_shape_renders_test_or_judgment_not_both(blocks, lane):
    """R3. The stage-report contract requires `trigger`, `path`, `impact` and
    **one of** `test` or `judgment` — `judgment` is for the finding no test can
    show. `_severity_table` joins `report_fields` with commas, so the blocking
    rows render "with `trigger`, `path`, `impact`, `test`, `judgment`", which
    reads as five required parts and disagrees with the table in
    `code_review_rules_v1.md` the same migration points every reviewer at. Two
    copies of one rule, differing: the defect this ticket exists to remove."""
    table = blocks[lane].split(rnd.SEVERITY_HEADING, 1)[1]
    table = re.split(r"\n#{2,4} ", table, maxsplit=1)[0]

    for row in cat.SEVERITY_TABLE:
        if not (row.blocking and {"test", "judgment"} <= set(row.report_fields)):
            continue
        line = next(line for line in table.splitlines() if line.startswith(f"| {row.repo_tier} "))
        assert "`test` or `judgment`" in line, line


# ---------------------------------------------------------------------------
# R4 — both headings, always, worded apart.
# ---------------------------------------------------------------------------


def test_the_two_headings_are_worded_differently_from_each_other():
    """R4.b. The failure the criterion exists to stop is a scope exclusion read
    as a coverage claim; identical or near-identical headings re-create it even
    when both sections render."""
    coverage, scope = rnd.COVERAGE_HEADING.lower(), rnd.SCOPE_HEADING.lower()

    assert coverage != scope
    assert "scope" in scope, rnd.SCOPE_HEADING
    assert "not a coverage claim" in scope, rnd.SCOPE_HEADING
    assert "scope" not in coverage, rnd.COVERAGE_HEADING


@pytest.mark.parametrize("lane", (*LANES, UNCLAIMED_LANE))
def test_both_headings_render_for_every_lane(blocks, lane):
    """R4.b/d. Parameterised over a lane the catalog declares nothing for: a
    renderer that drops an empty section passes for all four real lanes and
    produces, for the fifth, a block whose silence reads as "nothing is gated"."""
    body = blocks.get(lane) or review_directive_block(lane, set(), OWN_CHECKOUT_ROOT)

    assert rnd.COVERAGE_HEADING in body
    assert rnd.SCOPE_HEADING in body


def test_a_lane_with_no_gate_rows_still_says_the_list_is_empty_for_it():
    """R4.d. An empty section with a heading and nothing under it is read as a
    rendering bug; a line that says the list is empty for THIS LANE is read as an
    answer. The distinction is the criterion."""
    body = review_directive_block(UNCLAIMED_LANE, set(), OWN_CHECKOUT_ROOT)
    section = body.split(rnd.COVERAGE_HEADING, 1)[1].split(rnd.SCOPE_HEADING, 1)[0]

    assert section.strip(), "the COVERAGE heading rendered with nothing under it"
    assert "empty" in section.lower() or "no gate" in section.lower(), section


@pytest.mark.parametrize("lane", LANES)
def test_every_scope_entry_renders_with_the_owner_it_names(blocks, lane):
    """R4.c, rendered. The catalog test proves the owner was declared; this one
    proves the reviewer is told it."""
    body = blocks[lane]

    for row in cat.SCOPE_EXCLUSIONS:
        if row.reason is cat.SilenceReason.SCOPE:
            assert row.subject in body, row.subject
            assert row.authority in body, f"{row.subject} renders without its owner"


# ---------------------------------------------------------------------------
# R5 — routed by the diff, and never dropped.
# ---------------------------------------------------------------------------


def test_a_diff_touching_the_migrations_directory_matches_that_class_first():
    """R5.a. The authority doc is what makes the class actionable: a class name
    with no document is a label."""
    migrations = next(
        risk for risk in cat.RISK_CLASSES if any("db/versions" in t for t in risk.triggers)
    )

    body = review_directive_block("architecture_reviewer", {MIGRATION_PATH}, OWN_CHECKOUT_ROOT)

    assert rnd.RISK_HEADING in body
    assert migrations.name in body
    assert migrations.authority in body


def test_a_matched_class_is_rendered_ahead_of_the_unmatched_index():
    """R5's "matched classes with their authority first". Rendering the index
    first buries the one class the diff actually calls for."""
    body = review_directive_block("architecture_reviewer", {MIGRATION_PATH}, OWN_CHECKOUT_ROOT)
    migrations = next(
        risk for risk in cat.RISK_CLASSES if any("db/versions" in t for t in risk.triggers)
    )
    others = [
        risk
        for risk in cat.RISK_CLASSES
        if risk is not migrations and "architecture_reviewer" in risk.lanes
    ]

    assert others, "nothing to compare the ordering against"
    assert body.index(migrations.name) < min(body.index(risk.name) for risk in others)


def test_a_diff_that_matches_nothing_still_renders_every_class_as_an_index():
    """R5.b, and the "route, but never drop" rule. A trigger list is a judgment
    call, so a class whose triggers are too narrow must stay visible rather than
    vanish."""
    body = review_directive_block("architecture_reviewer", {"README.md"}, OWN_CHECKOUT_ROOT)

    for risk in cat.RISK_CLASSES:
        if "architecture_reviewer" in risk.lanes:
            assert risk.name in body, f"{risk.name} vanished on a diff it does not match"


def test_unknown_changed_paths_and_a_known_empty_diff_render_differently():
    """R5.c. `changed_paths_outside_stage` returns `None` for unknown and
    `set()` for empty on purpose; collapsing them with `or set()` is one
    character and tells a reviewer every class was filtered out when in fact
    nothing was known."""
    unknown = review_directive_block("architecture_reviewer", None, OWN_CHECKOUT_ROOT)
    empty = review_directive_block("architecture_reviewer", set(), OWN_CHECKOUT_ROOT)

    assert unknown != empty


def test_unknown_changed_paths_say_so_in_words_and_list_every_class():
    """R5.c's explicit line. Silence here reads as "this diff touches nothing
    risky", which is the opposite of what `None` means."""
    body = review_directive_block("architecture_reviewer", None, OWN_CHECKOUT_ROOT)
    lowered = body.lower()

    assert "no changed paths" in lowered or "unfiltered" in lowered, body[:600]
    for risk in cat.RISK_CLASSES:
        if "architecture_reviewer" in risk.lanes:
            assert risk.name in body


def test_the_agents_md_row_for_the_touched_module_is_rendered():
    """R5's `map_rows`. `code_map.lookup_entries` is the index — no second one —
    and the row is what points a reviewer at the file rather than the directory."""
    body = review_directive_block("architecture_reviewer", {MIGRATION_PATH}, OWN_CHECKOUT_ROOT)

    assert "db/versions/" in body


def test_rendering_is_deterministic_for_the_same_inputs():
    """A set has no order. A renderer that iterates `changed_paths` directly
    produces a different block per process, so two review rounds on one diff
    disagree and nothing says why."""
    paths = {MIGRATION_PATH, "client/src/pages/Tickets.tsx", "AGENTS.md"}

    first = review_directive_block("architecture_reviewer", set(paths), OWN_CHECKOUT_ROOT)
    second = review_directive_block("architecture_reviewer", set(paths), OWN_CHECKOUT_ROOT)

    assert first == second


# ---------------------------------------------------------------------------
# R6.b — both sentences on every rendered row.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lane", LANES)
def test_every_rendered_gate_row_prints_what_it_does_not_cover(blocks, lane):
    """R6.b. The catalog test proves the sentence was written; only this one
    proves the reviewer reads it. A renderer that prints `covers` alone passes
    every catalog assertion and ships the exact harm R6 exists to prevent."""
    body = blocks[lane]

    for row in cat.GATE_COVERAGE:
        if lane in row.lanes:
            assert row.covers in body, f"{row.gate_key} renders without `covers`"
            assert row.does_not_cover in body, f"{row.gate_key} renders without `does_not_cover`"


# ---------------------------------------------------------------------------
# R9.d — the size the four lanes actually pay for.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lane", LANES)
def test_each_lanes_block_is_under_four_thousand_characters(blocks, lane):
    """R9.d. Measured on the resolved text, which is what the agent receives and
    what `titled_block` measures against the cap. The tension this test exists to
    surface: 35 gate rows carrying two sentences each cannot all render into one
    lane under 4,000 characters, so the per-lane split has to be real."""
    assert len(_resolved(blocks[lane])) < 4000, len(_resolved(blocks[lane]))


#: What production actually hands the renderer: a diff, not an empty set.
#: `review_dispatch.changed_paths_outside_stage` returns the paths a ticket's
#: runs changed, or `None`; `set()` is the one case a real review round cannot
#: produce once any stage has run.
REAL_DIFFS = {
    "one server path": {"server/loregarden/services/review_directive/render.py"},
    "one client path": {"client/src/pages/Board.tsx"},
    "unknown": None,
}


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("diff", sorted(REAL_DIFFS), ids=sorted(REAL_DIFFS))
def test_each_lanes_block_is_under_four_thousand_characters_on_a_real_diff(lane, diff):
    """R9.d, on the input the lane is rendered for. The test above measures the
    empty diff — the smallest block the renderer can produce and the one case
    production never passes, because a matched risk class and its AGENTS.md rows
    are what a real diff adds. A bound asserted only on the case that cannot
    occur is a check that examined nothing."""
    body, unresolved = resolve_placeholders(
        review_directive_block(lane, REAL_DIFFS[diff], OWN_CHECKOUT_ROOT),
        repo_root=OWN_CHECKOUT_ROOT,
    )

    assert not unresolved, [item.describe() for item in unresolved]
    assert len(body) < 4000, (lane, diff, len(body))


def test_an_empty_lane_still_renders_a_block_rather_than_an_empty_string():
    """`titled_block` drops a block whose body is empty, so returning "" for a
    lane with no gate rows removes the severity table and the risk index too —
    silently, with no heading to notice the absence by."""
    body = review_directive_block(UNCLAIMED_LANE, set(), OWN_CHECKOUT_ROOT)

    assert body.strip()
    assert all(row.repo_tier in body for row in cat.SEVERITY_TABLE)
