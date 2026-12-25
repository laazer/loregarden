"""The publish-failure card names whose record is wrong, before the branch and the cut.

lg-carry-product-3506, criteria 6 and 9; decisions D1, D2, D5, D6 and the error
state of artifact e515616e-ab6a-4515-895c-5e5cd9a44b3e.

Measured, on the live database: 68 "Publish failed" cards have ever been filed,
31 of them ignored. lg-carry-product-817 carries 25, ten on 2026-12-24, nine of
those ignored. Every one named only the branch and the cut sha, and the 14:20
card's one informative line was cut mid-word ("so the red says nothing about
the") by `artifact_service.BLOCKING_ISSUE_INLINE_LIMIT`. The inbox was reached;
nothing in it said whose record was wrong.

These tests ask `report_publish_failure` for the card directly, from a refusal
it is handed. No git, no cut, no suite: the question is what the composer does
with a structured refusal, and driving a whole publish to ask it would charge
every assertion the cost of a real verification. `test_publish_refusal.py` is
where the refusal is produced by the real path.
"""

from __future__ import annotations

import json
import re

import pytest
from loregarden.models.domain import Workspace
from loregarden.services.publish_cards import PUBLISH_CARD_PREFIX, publish_card_title
from loregarden.services.publish_tree import PublishOutcome
from loregarden.services.tree_publish_scheduler import report_publish_failure
from sqlmodel import Session
from tests.worktree_helpers import make_tree_ticket

BRANCH = "integration/lg-carry-product-817"
CUT = "98586a06910a1b2c3d4e5f60718293a4b5c6d7e8"
STALE_VALUE = (
    "server/tests/test_gate_verdict_lines.py::test_all_seven_real_gates_report_a_non_zero_count"
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    workspace = Workspace(slug="card-copy", name="card-copy", repo_path=str(tmp_path))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


@pytest.fixture(name="root")
def root_fixture(session, workspace):
    return make_tree_ticket(session, workspace, "lg-carry-product-817")


def _records(*rows):
    """`StaleRecord`s for ``(external_id, field, value)`` rows.

    Imported inside the helper so the whole module still collects before
    `services/publish_refusal.py` exists; the tests then fail in the call phase,
    which is where a "not built yet" belongs.
    """
    from loregarden.services.publish_refusal import StaleRecord

    return tuple(
        StaleRecord(external_id=external_id, field=field, value=value)
        for external_id, field, value in rows
    )


def _refused(*rows, unattributable: str = "") -> PublishOutcome:
    """The outcome a fix-coverage refusal hands `report_publish_failure`."""
    from loregarden.services.publish_refusal import FixCoverageRefusal

    return PublishOutcome(
        ok=False,
        branch=BRANCH,
        tip=CUT,
        detail=f"{BRANCH} was not published: its cut {CUT[:12]} fails verification.",
        refusal=FixCoverageRefusal(records=_records(*rows), unattributable=unattributable),
    )


ONE_STALE = ("lg-carry-product-3279", "Prevention", STALE_VALUE)


# ---- criterion 6 / D1: the owning record's identity comes first ------------


def test_the_publish_card_names_the_owning_ticket_field_and_value_before_the_branch(session, root):
    card = report_publish_failure(session, root, _refused(ONE_STALE))

    for fact in ("lg-carry-product-3279", "Prevention", STALE_VALUE):
        assert fact in card.impact, f"the card never names {fact!r}: {card.impact!r}"
    assert card.impact.index("lg-carry-product-3279") < card.impact.index(BRANCH), (
        "the operator needs the ticket that owes the fix before the branch that cannot publish"
    )
    assert card.impact.index(STALE_VALUE) < card.impact.index(CUT[:12]), (
        "and the unresolvable value before the cut sha"
    )


# ---- criterion 6 / D2: the card body is not built to the 200-char limit ----


def test_the_blocking_issue_line_fits_200_chars_and_the_card_body_is_not_truncated(session, root):
    """The 200 is `artifact_service.BLOCKING_ISSUE_INLINE_LIMIT`, which bounds the
    blocking-issue message. `Approval.impact` has no such limit — live publish
    impacts run 342-3562 characters — and inheriting it is what cut the only
    sentence worth reading in half."""
    from loregarden.services.artifact_service import BLOCKING_ISSUE_INLINE_LIMIT
    from loregarden.services.publish_refusal import blocking_issue_line

    outcome = _refused(ONE_STALE)
    line = blocking_issue_line(outcome.refusal)
    card = report_publish_failure(session, root, outcome)

    assert len(line) <= BLOCKING_ISSUE_INLINE_LIMIT, f"{len(line)} characters: {line!r}"
    for fact in ("lg-carry-product-3279", "Prevention", "test_all_seven_real_gates"):
        assert fact in line, f"and still names {fact!r} inside the limit: {line!r}"
    assert STALE_VALUE in card.impact, (
        "the card carries the whole value; it is not built to the blocking-issue budget"
    )
    assert not card.impact.rstrip().endswith("the"), "and it does not stop mid-word"


# ---- criterion 9 / D5, D6: the action, and the title -----------------------


def test_the_card_keeps_the_republish_action_and_says_it_will_be_refused(session, root):
    """Removing the action would make the card a dead end, and the command is
    still correct once the record is fixed."""
    card = report_publish_failure(session, root, _refused(ONE_STALE))

    assert "loregarden_land_ticket" in (card.tool_name or ""), "the republish action stays"
    assert "ticket_id=lg-carry-product-817" in card.tool_name, "and still names the root"
    assert re.search(
        r"Publishing again will be refused on the same record until it is corrected",
        card.impact,
    ), f"D5's sentence is missing: {card.impact!r}"
    assert "lg-carry-product-3279" in card.impact.split("corrected", 1)[1], (
        "and it names the record to fix first"
    )


def test_the_publish_card_title_prefix_is_unchanged(session, root):
    """`close_publish_card` and the stale-card sweep find cards by this prefix;
    retitling would orphan every pending card."""
    card = report_publish_failure(session, root, _refused(ONE_STALE))

    assert card.title == publish_card_title(root)
    assert card.title.startswith(PUBLISH_CARD_PREFIX)
    assert card.title == "Publish failed: lg-carry-product-817"


# ---- criterion 8 / D3: three named, the rest counted ----------------------


def test_the_card_names_three_records_in_external_id_order_then_counts_the_rest(session, root):
    """The composer's half of criterion 8. `test_publish_refusal.py` asserts the
    other half — that every one of them still gets a repair turn."""
    card = report_publish_failure(
        session,
        root,
        _refused(
            ("lg-stale-d", "Prevention", "server/tests/test_d.py::test_d"),
            ("lg-stale-b", "Prevention", "server/tests/test_b.py::test_b"),
            ("lg-stale-a", "Re-entry", "`stale_parks_are_closed`"),
            ("lg-stale-c", "Prevention", "server/tests/test_c.py::test_c"),
        ),
    )

    positions = [card.impact.find(name) for name in ("lg-stale-a", "lg-stale-b", "lg-stale-c")]
    assert all(position >= 0 for position in positions), f"three named: {card.impact!r}"
    assert positions == sorted(positions), "ordered by owning external id"
    assert "lg-stale-d" not in card.impact, "the fourth is counted, not named"
    assert "1 more stale fix-coverage record" in card.impact
    assert "Publish verification output" in card.impact, "pointing at the full list"


# ---- criterion 9 / the error state ----------------------------------------


def test_an_unattributable_fix_coverage_refusal_says_so_rather_than_falling_back(session, root):
    """The check refused and no ticket, field or value could be parsed out of it.

    Falling back silently to the branch-and-sha line is the state this ticket
    exists to end, worn as the fix's error path: the card would look exactly
    like the nine that were ignored.
    """
    card = report_publish_failure(
        session,
        root,
        _refused(unattributable="::error::the body could not be attributed to any ticket"),
    )

    assert re.search(r"could not|cannot", card.impact), (
        f"the card must say the refusal is unattributable: {card.impact!r}"
    )
    assert "fix coverage" in card.impact.lower(), "and that fix coverage is what refused it"
    assert "Publish verification output" in card.impact, "and point at the output"


# ---- criterion 7 / D4: one card, refreshed and counted --------------------

REPEAT_LINE = re.compile(r"Refused (\d+) times since [^;]+; no new cut was taken\.")


def test_a_repeat_refusal_refreshes_the_one_card_and_counts_itself(session, root):
    """The composer's half of criterion 7. The ten cards of 2026-12-24 were all
    byte-distinct, so `card.impact != impact` never matched; the count has to
    come from the refusal, not from comparing rendered text."""
    outcome = _refused(ONE_STALE)

    first = report_publish_failure(session, root, outcome)
    second = report_publish_failure(session, root, outcome)
    third = report_publish_failure(session, root, outcome)

    assert first.id == second.id == third.id, "one standing refusal, one card"
    session.refresh(third)
    match = REPEAT_LINE.search(third.impact)
    assert match, f"D4's count line is missing: {third.impact!r}"
    assert match.group(1) == "3", "and it counts the refusals, not the renderings"
    assert json.loads(third.tool_input_json or "{}").get("command"), (
        "the prepared action survives the refresh"
    )
