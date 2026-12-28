"""A criterion is settled met only on test ids the gate can find (lg-loregarden-rework-3402).

In the 30 days to 2026-12-16 the check before the gate sent tickets back to
verify over 248 distinct test ids it reported `not found`. 159 were paths
written from inside a workspace directory, and 45 were real jest tests whose
names are in no file: `.each` expansions and describe-qualified full names.
Each cost a whole verifier run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import AgentRun, RunStatus, Ticket
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.criterion_ledger import settlements_of
from loregarden.services.jest_test_names import names_a_jest_test
from loregarden.services.named_tests import named_test_exists
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from sqlmodel import Session
from tests.factories import make_workspace_ticket

CRITERION = "Errors name the arm"
PY_ID = "server/tests/test_arms.py::test_names_the_arm"

JEST_SOURCE = """
describe("the composer's file picker", () => {
  it("renders a real file input behind the button", () => {});
  describe("when disabled", () => {
    it("disables the paperclip", () => {});
  });
});
it.each(PAIRS)("%s clears 4.5:1", (selector, rule) => {});
test.each([[1, 2], [3, (4)]])("adds %i and %i", (a, b) => {});
it.each`
  a    | b
  ${1} | ${2}
`("returns $a plus $b", ({ a, b }) => {});
it(`contains no colour literal — ${file}`, () => {});
it.each(ROWS)("%s", () => {});
"""


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    seed_database(db_session)
    ticket = make_workspace_ticket(db_session, "cti-ticket")
    ticket.acceptance_criteria_json = serialize_criteria([CRITERION])
    db_session.add(ticket)
    db_session.commit()
    root = _root(db_session, ticket)
    (root / "server/tests").mkdir(parents=True, exist_ok=True)
    (root / "server/tests/test_arms.py").write_text("def test_names_the_arm():\n    pass\n")
    return ticket


def _root(session: Session, ticket: Ticket) -> Path:
    return resolve_ticket_root(session, ticket, workspace_for_ticket(session, ticket))


def _settle(session: Session, ticket: Ticket, tests: list[str]) -> dict:
    run = AgentRun(
        run_code="verifier-cti",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="verifier",
        stage_key="verify",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    return json.loads(
        execute_tool(
            session,
            "loregarden_settle_criterion",
            normalize_tool_arguments(
                "loregarden_settle_criterion",
                {
                    "ticket_id": ticket.id,
                    "criterion": CRITERION,
                    "disposition": "met",
                    "tests": tests,
                    "reason": "because",
                },
            ),
            orchestrated=True,
            run_id=run.id,
        )
    )


def test_a_test_id_that_resolves_is_settled(db_session, ticket):
    assert _settle(db_session, ticket, [PY_ID])["disposition"] == "met"


def test_an_id_spelled_from_inside_a_workspace_dir_is_refused_with_the_spelling_that_resolves(
    db_session, ticket
):
    """159 of 248: `tests/x.py::…` written for `server/tests/x.py::…`."""
    with pytest.raises(ValueError) as refused:
        _settle(db_session, ticket, ["tests/test_arms.py::test_names_the_arm"])

    message = str(refused.value)
    assert "tests/test_arms.py::test_names_the_arm" in message
    assert f"did you mean {PY_ID}?" in message
    assert "path from the repository root" in message
    assert settlements_of(db_session, ticket) == {}, "nothing written"


def test_every_unresolved_id_is_named_and_none_is_rewritten(db_session, ticket):
    missing = "server/tests/test_arms.py::test_not_there"
    with pytest.raises(ValueError) as refused:
        _settle(db_session, ticket, [PY_ID, missing, "nowhere/x.py::test_y"])

    message = str(refused.value)
    assert missing in message and "nowhere/x.py::test_y" in message
    assert f"- {PY_ID}" not in message, "the id that resolves is not listed"
    assert "did you mean" not in message, "nothing resolves under another directory"
    assert settlements_of(db_session, ticket) == {}


def test_a_settlement_with_no_checkout_is_refused_not_accepted_unchecked(db_session, ticket):
    root = _root(db_session, ticket)
    workspace = workspace_for_ticket(db_session, ticket)
    workspace.repo_path = str(root / "gone")
    db_session.add(workspace)
    db_session.commit()

    with pytest.raises(ValueError, match="does not exist"):
        _settle(db_session, ticket, [PY_ID])
    assert settlements_of(db_session, ticket) == {}


@pytest.mark.parametrize(
    "name",
    [
        "the composer's file picker renders a real file input behind the button",
        "the composer's file picker when disabled disables the paperclip",
        "renders a real file input behind the button",
        ".chat-wb-status clears 4.5:1",
        "adds 1 and 2",
        "returns 1 plus 2",
        "contains no colour literal — grammar.ts",
    ],
)
def test_a_name_jest_gives_a_test_is_found(name):
    assert names_a_jest_test(JEST_SOURCE, name)


@pytest.mark.parametrize(
    "name",
    [
        "anything at all",
        "nonsense clears 9:1",
        "the composer's file picker",
        "when disabled the composer's file picker disables",
    ],
)
def test_a_name_no_test_is_given_is_not_found(name):
    """A bare `%s` title has too few literal characters to match anything."""
    assert not names_a_jest_test(JEST_SOURCE, name)


def test_named_test_exists_reads_jest_names_but_leaves_pytest_ids_literal(tmp_path):
    (tmp_path / "client").mkdir()
    (tmp_path / "client/a.test.ts").write_text(JEST_SOURCE)
    (tmp_path / "t.py").write_text("def test_x():\n    pass\n")

    assert named_test_exists(tmp_path, 'client/a.test.ts::".chat-wb-status clears 4.5:1"')
    assert not named_test_exists(tmp_path, 'client/a.test.ts::"nonsense clears 9:1"')
    assert named_test_exists(tmp_path, "t.py::test_x[case-1]")
    assert not named_test_exists(tmp_path, "t.py::test_y")
