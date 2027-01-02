"""One `CI refused:` card per workspace, naming the account action (criteria 4, 6, 7).

Measured on the live database read-only (ui-design D4): the 15 refused poll
results since 2026-12-28T18:04 are 45 check runs over 4 PRs and 2 tickets in one
workspace. Keyed per check run the card fires 45 times in four days — about 8% of
the inbox's entire 536-card history for one fact a person acts on once. So it is
keyed on workspace_id + title, following `merge_queue_cards`, and refreshed in
place.

The API these tests pin, which does not exist yet — a card module beside
`merge_queue_cards`:

* ``ci_refused_cards.CARD_PREFIX = "CI refused: "`` and ``card_title(workspace)``
* ``ci_refused_cards.Refusal`` — pr_number, checks, messages, owner, repo,
  owner_is_organization, details_url
* ``ci_refused_cards.file_refused_card(session, workspace, refusal) -> Approval``
* ``ci_refused_cards.pending_cards(session, workspace) -> list[Approval]``
* ``ci_refused_cards.close_cards(session, workspace, *, reason) -> int``
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    HumanActionTier,
    Workspace,
)
from loregarden.services.ci_refused_cards import (
    CARD_PREFIX,
    Refusal,
    card_title,
    close_cards,
    file_refused_card,
    pending_cards,
)
from sqlmodel import Session, select
from tests.test_ci_never_started import BILLING_MESSAGE, ENOSPC_MESSAGE

USER_BILLING_URL = "https://github.com/settings/billing"
ORG_BILLING_URL = "https://github.com/organizations/laazer/settings/billing"
DETAILS_URL = "https://github.com/laazer/loremaker/actions/runs/52408863062/job/162115603768"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    ws = Workspace(slug="loremaker", name="loremaker", repo_path=str(tmp_path))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="other_workspace")
def other_workspace_fixture(session, tmp_path):
    ws = Workspace(slug="blobert", name="blobert", repo_path=str(tmp_path / "blobert"))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _refusal(**kwargs) -> Refusal:
    """The laazer/loremaker PR #86 refusal, as observed 2026-12-28."""
    fields = {
        "pr_number": 86,
        "checks": ["Server", "Client", "Gates (PR diff)"],
        "messages": [BILLING_MESSAGE],
        "owner": "laazer",
        "repo": "loremaker",
        "owner_is_organization": False,
        "details_url": DETAILS_URL,
    }
    return Refusal(**{**fields, **kwargs})


def _cards(session, workspace) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.workspace_id == workspace.id,
                Approval.status == ApprovalStatus.PENDING,
            )
        ).all()
    )


# -- Criterion 7: one card per workspace, refreshed in place ---------------------


def test_one_card_is_filed_for_a_workspaces_refusal(session, workspace):
    card = file_refused_card(session, workspace, _refusal())
    assert card.kind is ApprovalKind.HUMAN_ACTION
    assert card.title == f"{CARD_PREFIX}loremaker"
    assert card.workspace_id == workspace.id
    assert card.status is ApprovalStatus.PENDING
    assert card.level == "high"


def test_forty_five_refused_check_runs_file_one_card(session, workspace):
    """The volume decision, at the volume measured: 45 check runs, 4 PRs, 1 card."""
    for number in (86, 87, 88, 89):
        for index in range(11):
            file_refused_card(
                session,
                workspace,
                _refusal(pr_number=number, details_url=f"{DETAILS_URL}{index}"),
            )
    assert len(_cards(session, workspace)) == 1


def test_a_second_poll_refreshes_the_card_rather_than_filing_another(session, workspace):
    first = file_refused_card(session, workspace, _refusal())
    second = file_refused_card(session, workspace, _refusal(pr_number=87))
    assert second.id == first.id
    assert len(_cards(session, workspace)) == 1
    assert "#87" in second.impact, "a refreshed card shows what the latest poll saw"


def test_a_refreshed_card_is_not_re_filed_when_nothing_changed(session, workspace):
    """Determinism, and the write this path must not make on every tick.

    `approvals` has no `updated_at` column (`tables.py:964`), so the write is
    observed through the session rather than through a timestamp: a refresh
    that changed nothing must leave nothing dirty to flush. This runs on every
    poll of every refused PR, and a write per tick is a chance to queue behind
    another writer and fail with "database is locked".
    """
    first = file_refused_card(session, workspace, _refusal())
    before = (first.id, first.impact)
    again = file_refused_card(session, workspace, _refusal())
    assert (again.id, again.impact) == before
    assert not session.dirty, "an unchanged card must not be written again"


def test_each_workspace_gets_its_own_card(session, workspace, other_workspace):
    """loremaker and blobert are both refused; one card must not stand for both."""
    file_refused_card(session, workspace, _refusal())
    file_refused_card(session, other_workspace, _refusal(repo="blobert", pr_number=159))
    assert len(_cards(session, workspace)) == 1
    assert len(_cards(session, other_workspace)) == 1
    assert card_title(workspace) != card_title(other_workspace)


def test_the_card_is_keyed_on_the_workspace_not_a_root_ticket(session, workspace):
    """C1: a card keyed to one tree's root is invisible to the workspace's other trees."""
    card = file_refused_card(session, workspace, _refusal())
    found = pending_cards(session, workspace)
    assert [c.id for c in found] == [card.id]
    assert card.ticket_id in (None, "")


def test_the_card_closes_itself_when_a_check_run_reaches_its_first_step(session, workspace):
    """D8: Ignore is its one answer, and nothing a person does closes it.

    The inbox is empty at rest (0 pending, 536 all-time), so a card that outlives
    its cause is the whole inbox.
    """
    file_refused_card(session, workspace, _refusal())
    assert close_cards(session, workspace, reason="a check run reached its first step") == 1
    assert _cards(session, workspace) == []
    assert close_cards(session, workspace, reason="already closed") == 0


# -- Criterion 7: the message bounds --------------------------------------------


def test_at_most_three_messages_are_shown(session, workspace):
    messages = [f"{index}: {BILLING_MESSAGE}" for index in range(7)]
    card = file_refused_card(session, workspace, _refusal(messages=messages))
    shown = [m for m in messages if m in card.impact]
    assert len(shown) == 3
    assert shown == messages[:3], "the first three, in the order GitHub gave them"


def test_a_long_message_is_cut_at_240_characters(session, workspace):
    """The boundary: the billing message is 173 characters, so the cap is headroom."""
    long = "x" * 600
    card = file_refused_card(session, workspace, _refusal(messages=[long]))
    assert "x" * 240 in card.impact
    assert "x" * 241 not in card.impact


def test_a_message_at_the_cap_is_not_cut(session, workspace):
    exact = "y" * 240
    card = file_refused_card(session, workspace, _refusal(messages=[exact]))
    assert exact in card.impact
    assert "…" not in card.impact.split(exact)[1][:2]


def test_the_billing_sentence_is_quoted_verbatim(session, workspace):
    """D7: GitHub wrote it for a person and it names the remedy. No paraphrase."""
    card = file_refused_card(session, workspace, _refusal())
    assert BILLING_MESSAGE in card.impact


def test_a_card_with_no_message_is_not_filed(session, workspace):
    """Empty input: with no failure-level annotation there is no refusal to report."""
    with pytest.raises(ValueError, match="message"):
        file_refused_card(session, workspace, _refusal(messages=[]))


# -- Criterion 6: where the link goes, and where it travels ----------------------


def test_the_billing_link_is_in_the_impact_markdown(session, workspace):
    """D5: `impact` renders through MarkdownContent; `prepared` is a plain <p>."""
    card = file_refused_card(session, workspace, _refusal())
    assert f"[Billing & plans]({USER_BILLING_URL})" in card.impact
    action = json.loads(card.tool_input_json or "{}")
    assert USER_BILLING_URL not in action.get("prepared", "")
    assert USER_BILLING_URL not in (card.checklist_json or "")


def test_an_organization_owned_repo_links_the_organization_billing_page(session, workspace):
    card = file_refused_card(session, workspace, _refusal(owner_is_organization=True))
    assert f"[Billing & plans]({ORG_BILLING_URL})" in card.impact
    assert USER_BILLING_URL not in card.impact


def test_any_other_failure_annotation_links_the_check_run_instead(session, workspace):
    """Two never-started causes are recorded; only one of them is about billing."""
    card = file_refused_card(session, workspace, _refusal(messages=[ENOSPC_MESSAGE]))
    assert DETAILS_URL in card.impact
    assert USER_BILLING_URL not in card.impact
    assert "Billing & plans" not in card.impact


def test_the_prepared_action_is_manual_and_shows_the_annotations_read(session, workspace):
    """The command is there so the operator can re-read GitHub's words themselves."""
    card = file_refused_card(session, workspace, _refusal())
    action = json.loads(card.tool_input_json or "{}")
    assert action["tier"] == HumanActionTier.MANUAL.value
    assert "check-runs/162115603768/annotations" in card.tool_name


def test_the_card_names_the_refused_checks_and_the_pull_request(session, workspace):
    """D6's first paragraph: what happened, in counts a person can check."""
    card = file_refused_card(session, workspace, _refusal())
    assert "#86" in card.impact
    assert "3" in card.impact


def test_the_card_does_not_call_it_a_code_failure(session, workspace):
    """Criterion 4: the card names the account action, never a code red."""
    card = file_refused_card(session, workspace, _refusal())
    lowered = card.impact.lower()
    assert "tests failed" not in lowered
    assert "no retry can change it" in lowered
