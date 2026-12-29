"""A database outage on the prior-work path raises (lg-code-knowledge-1146,
criterion 5, prior-work half).

`search_prior_work` ALREADY raises: there is no handler between `session.exec`
and `mcp/protocol.py`, and `mcp/shaped_errors.py` classifies on exception type
with a default branch, so an `OperationalError` keeps `isError`. Triage's claim
that it "still returns bare empty results rather than raising" was wrong on a
read, which is why criterion 5 asks for the TEST and nothing else — a raise
written where one already happens is a no-op diff presented as a fix.

So this module is a REGRESSION PIN, not a red test. It is expected to pass the
day it is written. What it buys is the half of the contract that no test holds
today: the next person who wraps this function to "make recall resilient" turns
an outage into "nothing like this has been tried", and nothing would stop them.

The name is spelled literally — no f-string, no parametrize over it — because
the name is the specification and a human greps the suite for it.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.services.prior_work import search_prior_work
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError
from sqlmodel import Session, SQLModel, create_engine


@pytest.fixture(name="session")
def session_fixture(tmp_path) -> Session:
    """A real, populated database — built here, never in a test body."""
    engine = create_engine(f"sqlite:///{tmp_path / 'pw.db'}")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    session.add(Workspace(id="ws", slug="ws", name="WS", repo_path="."))
    session.commit()
    session.add(
        Ticket(
            external_id="30-smart-import",
            workspace_id="ws",
            title="Smart ticket import from markdown",
            state=TicketState.DONE,
            work_item_type=WorkItemType.TASK,
        )
    )
    session.commit()
    return session


@pytest.fixture(name="healthy_hits")
def healthy_hits_fixture(session) -> list:
    """Proof the query matches BEFORE the outage, so the raise below cannot be
    green because the search would have returned nothing anyway."""
    hits = search_prior_work(session, "smart import of markdown", workspace_slug="ws")["results"]
    assert hits, "fixture: the healthy search must match the seeded ticket"
    return hits


@pytest.fixture(name="broken_session")
def broken_session_fixture(session, healthy_hits) -> Session:
    """The outage: the table the search reads is gone.

    A real `sqlalchemy.exc.OperationalError` out of `session.exec`, which is
    what a corrupted file, a schema the process cannot read and a database that
    went away all look like from here. A closed or mocked Session was rejected:
    the spec's risk 5 is precisely a mechanism that raises something the
    assertion does not match.
    """
    session.rollback()
    session.execute(text("DROP TABLE tickets"))
    session.commit()
    return session


def test_database_outage_is_not_an_empty_prior_work_list(broken_session):
    """Criterion 5, prior-work half. Paired with
    `test_database_outage_is_not_an_empty_memory_search`
    (tests/test_retrieval_degraded_legs.py).

    The one answer this may not give is `{"results": [], "basis": ...}`: an
    outage rendered as the cheapest of the emptinesses.
    """
    with pytest.raises(DatabaseError) as caught:
        search_prior_work(broken_session, "smart import of markdown", workspace_slug="ws")
    message = str(caught.value)
    assert "tickets" in message, (
        "the raise must name what could not be read; an unnamed database error "
        "sends an operator at the wrong system"
    )


def test_the_outage_mechanism_is_what_raises_and_not_the_scope_lookup(broken_session):
    """Mutation killed: the test above passing on an unrelated raise.

    `search_prior_work` has two arms that answer EMPTY without touching the
    ticket table: an unresolved workspace slug, and a query that tokenises to
    nothing. The first still answers over the broken database — proof the raise
    in the test above comes from the ticket read and not from setup — and the
    second raises, because it counts the corpus before it checks the terms.
    """
    unresolved = search_prior_work(
        broken_session, "smart import of markdown", workspace_slug="nosuchws"
    )
    assert unresolved["results"] == []
    assert unresolved["basis"].emptiness.value == "unresolved_scope"

    with pytest.raises(DatabaseError):
        search_prior_work(broken_session, "", workspace_slug="ws")
