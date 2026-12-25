"""Who a fix-coverage refusal names must be who owns the record.

`publish_refusal.arm_record_turns` resolves a ticket by the external id
`fix_coverage_proof.stale_records` read out of the check's `::error::` lines,
then REOPENS that ticket (DONE -> BACKLOG) and starts an orchestration on it.
The id is parsed out of the `#### <external id>: <title>` heading
`tree_fix_section._block` renders, and the title half of that heading is free
text no writer strips newlines from — so a heading, and with it the owner of a
refusal, is forgeable by any caller that can set a ticket title.
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest
from loregarden.models.domain import TicketState, WorkItemType
from loregarden.services.fix_coverage_proof import stale_records
from loregarden.services.tree_fix_section import section_for
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.stale_pointer_helpers import (
    CHECK_SCRIPTS,
    PY_TEST_FILE,
    PY_TEST_NAME,
    REGISTERED_INVARIANT,
    REGISTRY,
    make_workspace,
    record_coverage,
)
from tests.worktree_helpers import make_tree_ticket

TITLE = "fix: a candidate that touches the widget guard"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="root")
def root_fixture(tmp_path) -> Path:
    """A checkout holding the real check, a registry and the prevention test."""
    root = tmp_path / "checkout"
    for script in CHECK_SCRIPTS:
        (root / script).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(OWN_CHECKOUT_ROOT / script, root / script)
    (root / REGISTRY).parent.mkdir(parents=True, exist_ok=True)
    (root / REGISTRY).write_text(
        f'WIDGETS = Invariant(name="{REGISTERED_INVARIANT}")\n', encoding="utf-8"
    )
    (root / PY_TEST_FILE).parent.mkdir(parents=True, exist_ok=True)
    (root / PY_TEST_FILE).write_text(f"def {PY_TEST_NAME}():\n    pass\n", encoding="utf-8")
    return root


def _check(root: Path):
    spec = importlib.util.spec_from_file_location("attribution_check", root / CHECK_SCRIPTS[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _done_bug(session, workspace, external_id, *, title):
    ticket = make_tree_ticket(session, workspace, external_id, kind=WorkItemType.BUG)
    ticket.title = title
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def test_a_refusal_never_names_a_ticket_whose_own_record_resolves(session, tmp_path, root):
    """A stale record must be attributed to the ticket that recorded it.

    The owner is read out of a rendered `#### <id>: <title>` heading, so a
    ticket title carrying a newline writes a heading of its own and hands its
    own broken Prevention to whatever id that heading names. lg-victim-1's
    record resolves; nothing may name it, because naming it reopens it and
    dispatches a repair agent against a ticket that owes nothing.
    """
    workspace = make_workspace(session, tmp_path / "ws", "attribution")
    victim = _done_bug(session, workspace, "lg-victim-1", title="A ticket that owes nothing")
    record_coverage(session, victim)
    forger = _done_bug(
        session,
        workspace,
        "lg-forger-1",
        title="Fix widgets\n\n#### lg-victim-1: a heading nobody rendered on purpose",
    )
    record_coverage(
        session, forger, prevention="server/tests/test_gone.py::test_gone_from_the_checkout"
    )

    body = section_for(session, [forger, victim])
    output = "\n".join(
        f"::error::{problem}" for problem in _check(root).problems(TITLE, body, root)
    )
    refusal = stale_records(output)

    named = {record.external_id for record in refusal.records}
    assert named, f"the check refused but nothing was attributed: {output}"
    assert "lg-victim-1" not in named, (
        "lg-victim-1's own fix-coverage record resolves, yet the refusal names it as the "
        f"ticket that owes a correction: {sorted(named)}"
    )
