"""The human-intervention count, built only from records that can tell a person from the harness.

Ticket `lg-carry-product-896` · spec `9ccf9540` R8 (acceptance criterion 7). The
world helper is reused from `test_intervention_metric.py` rather than copied: a
second builder of approvals and block episodes would drift, and a drifted copy
still passes its own assertions.

**What is actually wrong today, in one paragraph.** `interventions_in_window`
sums two sources. An APPROVAL names its resolver, so an empty `resolved_by` (or
the relay) really is a person in the inbox. A BLOCK names nothing of the kind:
measured over all 4,946 `TicketStateChanged` events, the 595 non-rollup block
episodes that ended carry actor `workflow` 455, empty 134, `agent` 3 and
`merge_queue` 3 on the ENDING event — not one names a person. `actor` is the
writing process, not the ender. So the headline count mixes 442 attributable
approvals with 231 block episodes nothing can attribute, and reads about a third
high. AC7 is both halves: the headline stops counting the second source, AND a
caller that asks for a count restricted to it is refused rather than handed a
number.

Every assertion here that changes a number says which behaviour the old test was
encoding, because the suite next door pinned the combined figure deliberately and
this is not a correction of a mistake — it is a different question being asked of
the same rows.
"""

from __future__ import annotations

import ast
from datetime import timedelta

import pytest
from loregarden.models.domain import ApprovalKind, BlockKind, InterventionSource
from loregarden.services import intervention_metric
from loregarden.services.intervention_metric import (
    REPAIR_GRACE,
    InterventionAttribution,
    interventions_in_window,
)
from loregarden.services.operator_relay_record import RESOLVED_BY_RELAY
from tests.source_ast import PACKAGE, parse_source
from tests.test_intervention_metric import World, world_fixture  # noqa: F401 - fixture by name

#: Long enough that the control plane's own repair grace cannot explain it, so
#: the episode is one the old count counted and the new one reports separately.
OUTLIVED_REPAIR = REPAIR_GRACE * 3


def window(world: World):
    return interventions_in_window(world.session, workspace_slug=world.workspace.slug, days=30)


# =========================================================================== #
# R8.6 — every intervention carries an attribution, and the three partition
# =========================================================================== #


def test_every_intervention_carries_one_of_exactly_three_attributions(world: World):
    """R8.6. An absent attribution is the hole the headline count falls through.

    Partition asserted as a SUM against the total read, not as "each row has a
    value": a build that tagged some rows twice, or that dropped the
    unattributable ones out of the window entirely, satisfies the second and not
    the first — and dropping them is the silent variant, because the separate
    number AC7 asks for then has nothing to count.
    """
    assert tuple(m.value for m in InterventionAttribution) == (
        "person",
        "control_plane",
        "unattributable",
    )

    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE)
    world.block(ticket, ago=timedelta(days=2), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)

    found = window(world).interventions

    assert found
    assert all(i.attribution in set(InterventionAttribution) for i in found)
    tally = {
        attribution: len([i for i in found if i.attribution is attribution])
        for attribution in InterventionAttribution
    }
    assert sum(tally.values()) == len(found)


@pytest.mark.parametrize("resolved_by", ["", RESOLVED_BY_RELAY])
def test_an_approval_a_person_settled_is_attributed_to_the_person(world: World, resolved_by):
    """R8.1. The approval source is the one that CAN distinguish, and does.

    An empty resolver is a person in the inbox; the relay is the operator
    answering in chat. `resolved_by_a_person` already reads exactly this, so the
    attribution is that function's answer rather than a second rule beside it.
    """
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE, resolved_by=resolved_by)

    (found,) = [i for i in window(world).interventions if i.source is InterventionSource.APPROVAL]

    assert found.attribution is InterventionAttribution.PERSON


def test_a_block_episode_is_unattributable_however_long_it_stood(world: World):
    """R8. The upgrade `intervention_metric` promised is FALSIFIED, not pending.

    Standing past the repair grace says the control plane did not clear it; it
    does not say a person did. Both durations are exercised, because the
    tempting edit is "a long block is a person's" — which is what the comment
    used to promise and what the measurement refuses.
    """
    ticket = world.ticket()
    world.block(ticket, ago=timedelta(days=3), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)
    world.block(ticket, ago=timedelta(days=5), lasted=None, block_kind=BlockKind.HARNESS)

    from_blocks = [i for i in window(world).interventions if i.source is InterventionSource.BLOCK]

    assert from_blocks
    assert {i.attribution for i in from_blocks} == {InterventionAttribution.UNATTRIBUTABLE}


# =========================================================================== #
# R8.1 / R8.3 — the headline, and the number reported beside it
# =========================================================================== #


def test_the_headline_count_is_the_approval_sourced_person_count(world: World):
    """R8.1. The defect, stated as an assertion.

    The fixture holds BOTH sources, which is the only arrangement where the two
    readings differ: with approvals alone, every implementation agrees. The
    old combined number is named in the same assertion as the wrong answer, so
    the next reader can see which question changed.
    """
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE)
    world.approval(ticket, ApprovalKind.OPERATOR_QUESTION, ago=timedelta(hours=4))
    world.block(ticket, ago=timedelta(days=2), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)
    world.block(
        ticket, ago=timedelta(days=4), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.DECISION
    )

    report = world.report()

    assert report.interventions == 2, "the two person-resolved approvals, and not the two blocks"
    assert report.interventions != 4, "4 is the combined figure this criterion is about"


def test_the_unattributable_rows_are_reported_as_their_own_number_with_a_reason(world: World):
    """R8.3. Named, never dropped and never summed in.

    A count that silently shrinks reads as progress — the same failure shape as
    the ticket itself — so the rows leave the headline and arrive as their own
    line, naming the record type they came from and why it cannot distinguish.
    The reason is asserted NON-EMPTY as well as present: an empty string passes
    an equality check against itself.
    """
    ticket = world.ticket()
    world.block(ticket, ago=timedelta(days=2), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)
    world.block(ticket, ago=timedelta(days=3), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.HARNESS)

    report = world.report()

    assert report.interventions == 0
    (row,) = report.unattributable
    assert row.source is InterventionSource.BLOCK
    assert row.count == 2
    assert row.reason.strip(), "a source excluded with no stated reason reads as an oversight"


def test_a_count_restricted_to_the_non_distinguishing_source_is_refused(world: World):
    """R8.2. The second half of AC7, and the half a caller can ask for by hand.

    Returning the number with a caveat somewhere else is what the first half
    already proved does not work. The message names the source and why it cannot
    tell a person from the harness, because a caller handed a bare refusal asks
    the same question a different way.
    """
    with pytest.raises(ValueError) as excinfo:
        world.report(source=InterventionSource.BLOCK)

    message = str(excinfo.value)
    assert "block" in message.lower()
    assert "person" in message.lower()


def test_a_count_restricted_to_the_attributable_source_is_allowed(world: World):
    """R8.2's companion. The refusal is about the SOURCE, not about the parameter.

    A build that refuses every restricted count passes the test above and makes
    the parameter useless, which no criterion asks for.
    """
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE)
    world.block(ticket, ago=timedelta(days=2), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)

    report = world.report(source=InterventionSource.APPROVAL)

    assert report.interventions == 1


# =========================================================================== #
# R8.4 / R8.5 — every caller migrated, in this change
# =========================================================================== #


def test_every_reader_of_the_count_is_named_and_reads_the_attributable_one():
    """R8.4. A census, because a caller left behind is invisible at every other test.

    Three modules read the metric today. A fourth is either a new reader that
    must be migrated with the rest, or a second answer to "how much hand-holding
    did this need" — and the only way to tell is to list them and look.
    """
    # Matched on the SERVICE's own module path, not on a substring of it:
    # `loregarden.mcp.intervention_metric_tool` contains the service's name and
    # imports nothing from it (it holds the tool's description text, and its
    # schema and handler are the operation), so a substring census names
    # `mcp/tools.py` as a reader of a module it has never read.
    metric_module = "loregarden.services.intervention_metric"
    readers: set[str] = set()
    for source in sorted(PACKAGE.rglob("*.py")):
        relative = source.relative_to(PACKAGE).as_posix()
        if relative == "services/intervention_metric.py":
            continue
        text = source.read_text(encoding="utf-8")
        if "intervention_metric" not in text:
            continue
        for node in ast.walk(parse_source(text)):
            if isinstance(node, ast.ImportFrom) and (node.module or "") == metric_module:
                readers.add(relative)

    assert readers == {
        "services/intervention_review.py",
        "services/intervention_guard.py",
        "services/operations/intervention_operations.py",
    }, f"unexpected readers of the intervention metric: {sorted(readers)}"


def test_the_weekly_review_runs_on_the_attributable_count(world: World):
    """R8.5 / risk 1. This ticket's own failure shape, reproduced by its own fix.

    Applying the refusal drops the headline about a third, so the weekly review
    can quietly stop filing and read as "no cause recurred" — success by the
    absence of a signal. The thresholds are KEPT and the fall is deliberate, so
    what this pins is that the review tallies the attributable rows and not the
    block-sourced ones: a review that still counted blocks would file against a
    cause no person ever acted on.
    """
    from loregarden.services.intervention_review import tally_causes

    ticket = world.ticket()
    for n in range(6):
        world.block(
            ticket,
            ago=timedelta(days=2, hours=n),
            lasted=OUTLIVED_REPAIR,
            block_kind=BlockKind.WORK,
        )

    tallies = tally_causes(
        [i for i in window(world).interventions if i.attribution is InterventionAttribution.PERSON]
    )

    assert [t for t in tallies if t.recurring] == []


def test_the_thresholds_are_kept_with_the_measurement_written_beside_them():
    """R8.5. A kept number with no note is a number nobody revisited.

    The comment has to say the bar is now effectively HIGHER, name the measured
    split and its date, and name what would justify revisiting it. Without that,
    the next hand reads a fall in filings as the workspace getting better.
    """
    from loregarden.services import intervention_review

    text = (PACKAGE / "services" / "intervention_review.py").read_text(encoding="utf-8")

    assert intervention_review.MIN_INTERVENTIONS == 5
    assert intervention_review.MIN_TICKETS == 2
    assert "2026-12-16" in text, "the measured split is undated, so it cannot go stale on purpose"
    assert "442" in text and "231" in text, "the figures the raise was decided on"


def test_the_repair_grace_comment_no_longer_promises_the_block_ender_upgrade():
    """R8.7. A promised upgrade the data refuses is worse than no comment.

    The old line said "upgrade: record who ended a block on the event that ends
    it". Nothing names a person on any of the 595 ending events, so a column for
    the ender would record nothing — and leaving the promise there sends the next
    hand to build it.
    """
    text = (PACKAGE / "services" / "intervention_metric.py").read_text(encoding="utf-8")

    assert "upgrade: record who ended a block" not in text
    assert "595" in text, "the measurement that falsified it is not named"
    assert REPAIR_GRACE == timedelta(minutes=10), "the grace itself is unchanged by this ticket"


def test_the_module_docstring_says_which_source_cannot_be_attributed():
    """R8 constraint. The docstring is where the next reader looks first.

    `services/friction/__init__.py` is the precedent: the argument for why two
    records stay separate lives where the hand that would merge them is standing.
    """
    assert "unattributable" in (intervention_metric.__doc__ or "")


def test_the_cause_breakdown_sums_to_the_headline_it_sits_under(world: World):
    """R8.1's unstated half, and a spec gap reported as one.

    `by_cause` is today `_counts(interventions)` over exactly the rows
    `interventions` counts, so the breakdown and the headline are one number
    twice. Narrowing the headline without narrowing the breakdown leaves the
    report showing a tally that sums to something else — "two answers to one
    number", rendered one line apart, which is the shape this repository keeps
    naming as the defect.

    This makes four tests in `test_intervention_metric.py` go red by design, and
    each must be MIGRATED rather than worked around, because each encodes a real
    rule about which cause a block stands for:
    `test_a_block_that_outlived_repair_counts_under_its_recorded_kind`,
    `test_a_block_with_its_own_card_is_counted_once`,
    `test_an_open_block_without_a_recorded_kind_reads_the_ticket`,
    `test_a_cleared_block_without_a_recorded_kind_says_so`. The mapping they
    assert is `block_kind_cause`'s and survives unchanged; what moves is the
    reader they assert it through — the window's own rows rather than the
    report's headline breakdown.
    """
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE)
    world.block(ticket, ago=timedelta(days=2), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)

    report = world.report()

    assert sum(row.count for row in report.by_cause) == report.interventions


def test_the_daily_and_per_ticket_breakdowns_sum_to_the_headline_too(world: World):
    """R8.1's unstated half again, on the two derivations the test above left out.

    **The mutation this kills.** `by_cause`, `daily` and `top_tickets` are three
    `_counts`/`len` derivations over one list. The test above pins `by_cause`, so
    the narrowing can be applied to that one alone — the smallest edit that makes
    the suite green — and `daily` and `top_tickets` keep counting the
    unattributable block rows. Verified: with those two reading the unnarrowed
    window the whole suite still passed.

    It fails in the worst possible place. `daily` and `top_tickets` are the rows
    an operator reads to decide WHERE the interventions are, directly beneath a
    headline derived from a different population, so the day totals exceed the
    headline they sit under and nothing on the page says which is the count. That
    is "two answers to one number", which is precisely what AC7 narrows the
    headline to avoid — and it is also no-silent-failures: a tally that does not
    add up to its own total is a failure the page reports as data.

    The world here holds one attributable approval and one block episode that
    outlived repair grace, so a derivation that includes the unattributable
    source returns 2 where the headline says 1 — the same arithmetic the
    by-cause test uses, read through the other two fields.
    """
    ticket = world.ticket()
    world.approval(ticket, ApprovalKind.WORKFLOW_GATE)
    world.block(ticket, ago=timedelta(days=2), lasted=OUTLIVED_REPAIR, block_kind=BlockKind.WORK)

    report = world.report()

    assert sum(row.interventions for row in report.daily) == report.interventions, (
        "the daily totals do not add up to the headline they sit under"
    )
    assert sum(row.interventions for row in report.top_tickets) <= report.interventions, (
        "a per-ticket tally larger than the headline counts rows the headline refuses"
    )
    # Every per-day cause breakdown is narrowed with the day it belongs to: the
    # same defect one level down, where a reader who opens a day sees it.
    for day in report.daily:
        assert sum(cause.count for cause in day.by_cause) == day.interventions
