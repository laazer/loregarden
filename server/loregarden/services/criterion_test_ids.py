"""A criterion is settled met only on test ids the gate will be able to find.

`criterion_ledger.settle_met` stores the ids it is given, and the first reader
is the check before the gate (`criterion_check`), a full lap later. In the 30
days to 2026-12-16, 248 distinct ids came back `not found` there, and each
`not found` cost the ticket a whole verifier run to fix a spelling. 159 of them
were paths written from inside a workspace directory (`tests/x.py::…` for
`server/tests/x.py::…`), which the agent could have corrected in the same turn.

So the settle tool resolves each id with the gate's own reader
(`named_tests.named_test_exists`) against the ticket's checkout, and refuses
the settlement while the agent is still live. An id that would resolve with a
top-level directory in front of it is named with that spelling; it is never
rewritten for the agent.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.models.domain import Ticket
from loregarden.services.named_tests import TEST_ID_SHAPE, named_test_exists
from loregarden.services.pytest_test_names import pytest_ids_named
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from sqlmodel import Session


class UnresolvedTestIds(ValueError):
    """A settlement named tests the gate could not find. Nothing was written.

    A ValueError so the tool boundary returns it as an ``isError`` result.
    """


def _respelled(root: Path, test_id: str) -> str:
    """The id with a top-level directory of ``root`` in front, if that resolves."""
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        candidate = f"{child.name}/{test_id.strip()}"
        if named_test_exists(root, candidate):
            return candidate
    return ""


def _in_its_class(root: Path, test_id: str) -> str:
    """The id with the class the test is really in, if the file has the test at all."""
    target = root / test_id.split("::", 1)[0].strip()
    if target.suffix != ".py" or not target.is_file():
        return ""
    source = target.read_text(encoding="utf-8", errors="replace")
    return " or ".join((pytest_ids_named(source, test_id) or [])[:3])


def _line(root: Path, test_id: str) -> str:
    respelled = _in_its_class(root, test_id) or _respelled(root, test_id)
    return f"- {test_id}" + (f" (did you mean {respelled}?)" if respelled else "")


def refuse_unresolved_tests(session: Session, ticket: Ticket, tests: list[str]) -> None:
    """Raise `UnresolvedTestIds` unless every id in ``tests`` resolves in the checkout."""
    ids = [t.strip() for t in tests if t.strip()]
    if not ids:
        return
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        raise UnresolvedTestIds(
            f"{ticket.external_id} has no workspace, so the tests it is settled on cannot be "
            "found, and the gate could not rerun them."
        )
    root = resolve_ticket_root(session, ticket, workspace)
    if not root.is_dir():
        raise UnresolvedTestIds(
            f"{ticket.external_id}'s checkout {root} does not exist, so the tests it is "
            "settled on cannot be found, and the gate could not rerun them."
        )
    missing = [t for t in ids if not named_test_exists(root, t)]
    if not missing:
        return
    raise UnresolvedTestIds(
        f"Not settled: the gate reruns these by id from the root of {ticket.external_id}'s "
        "checkout and could not find them:\n"
        + "\n".join(_line(root, t) for t in missing)
        + f"\nA test id is {TEST_ID_SHAPE}, with the path from the repository root. "
        "Settle again with ids that resolve."
    )
