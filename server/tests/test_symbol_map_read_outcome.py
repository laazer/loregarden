"""A localisation read names its outcome (lg-code-knowledge-1146, criteria
8, 9 and 10).

The ticket's premise — "our localisation channel collapses all three into an
empty list" — is false as written: `MapRead` already carries a four-valued
`MapStatus`, and since lg-code-knowledge-1335 a `ParseCoverage` beside it. What
is missing is a NAMED outcome, so a consumer cannot collapse the three with
`if rows:`. `retrieval_budget.find_candidates` is that consumer: it spends its
fallback on `if not found:`, which is true both for a fresh index that
genuinely has no such symbol and for no partition at all.

**Two names these tests fix, which the criteria did not.** Criterion 8 asks for
"a closed enum beside Freshness" and "a DERIVED property" without naming
either. A test cannot be written against an unnamed property at all, so this
module fixes them, and the test-design artifact records the choice as a spec
gap with its default:

    models/domain/symbol_map_enums.py :: MapOutcome
        ANSWERED | DEGRADED | COULD_NOT_ANSWER
    services/symbol_map/store.py :: MapRead.outcome   (a property, no field)

The two arms marked INFERRED below are the ones criterion 8's three-way split
does not settle on its own — a stale or building index with NO rows. They read
COULD_NOT_ANSWER here, because an absent name under an index that describes
another commit has established nothing about this one. If the implementer
decides otherwise, those two tests change and the reason goes in the diff; the
rest of the module does not move.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from loregarden.models.domain import Freshness
from loregarden.models.domain.symbol_map_enums import MapOutcome
from loregarden.services.retrieval_budget import RunCheckout, find_candidates
from loregarden.services.symbol_map import build_symbol_map, definitions_for
from loregarden.services.symbol_map.freshness import partition_for
from loregarden.services.symbol_map.store import MapRead
from loregarden.services.symbol_map.values import ParseCoverage
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.retrieval_fixtures import make_run_fixture  # noqa: F401 - fixture by name
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    _commit,
    _init,
    _write,
    refresh_repo_fixture,
    session_fixture,
    workspace_fixture,
)

#: An AGENTS.md whose task row points at a file, so the fallback's effect is
#: observable: the words "migration registry" appear in no symbol name.
AGENTS_MD = """# Map

## WHERE TO LOOK

| Task | Location | Notes |
|------|----------|-------|
| Migration registry | `pkg/alpha.py` | `alpha` |
"""

MAP_QUERY = "Migration registry"


# --------------------------------------------------------------------------
# Criterion 8 — the named outcome, derived and unsettable.
# --------------------------------------------------------------------------


def _status(freshness: Freshness) -> object:
    """A `MapStatus` for one freshness, with every other field stated.

    `coverage` and `indexed_sha` carry no defaults on purpose, so a helper that
    guessed them would be inventing the claim those two fields exist to refuse.
    """
    from loregarden.services.symbol_map.freshness import MapStatus

    return MapStatus(
        freshness=freshness,
        age_ms=0,
        files_behind=0 if freshness is Freshness.MATCHES else 3,
        build_progress=None,
        coverage=ParseCoverage(files_in_scope=0, parsed=0, unsupported=0, parse_failed=0),
        indexed_sha=None if freshness is Freshness.NO_PARTITION else "a" * 40,
    )


def test_the_outcome_is_a_property_and_not_a_field():
    """The criterion's load-bearing word.

    A field can be written, and a written outcome can disagree with the status
    it is supposed to be computed from — which is the defect `MapRead` exists
    to prevent one layer up, where a `map_status()` the caller was trusted to
    call first was a convention and this is a contract.
    """
    assert "outcome" not in {f.name for f in dataclasses.fields(MapRead)}
    with pytest.raises(TypeError):
        MapRead(rows=[], status=_status(Freshness.MATCHES), outcome=MapOutcome.ANSWERED)


def test_the_outcome_cannot_be_assigned():
    read = MapRead(rows=[], status=_status(Freshness.MATCHES))
    with pytest.raises((AttributeError, TypeError)):
        read.outcome = MapOutcome.COULD_NOT_ANSWER  # type: ignore[misc]


@pytest.mark.parametrize(
    ("freshness", "rows", "expected"),
    [
        (Freshness.MATCHES, [], MapOutcome.ANSWERED),
        (Freshness.MATCHES, ["a row"], MapOutcome.ANSWERED),
        (Freshness.NO_PARTITION, [], MapOutcome.COULD_NOT_ANSWER),
        (Freshness.SHA_MISMATCH, ["a row"], MapOutcome.DEGRADED),
        (Freshness.BUILDING, ["a row"], MapOutcome.DEGRADED),
        # INFERRED, see the module docstring: nothing in criterion 8 settles
        # these two, and an absent name under an index describing another
        # commit has established nothing about this one.
        (Freshness.SHA_MISMATCH, [], MapOutcome.COULD_NOT_ANSWER),
        (Freshness.BUILDING, [], MapOutcome.COULD_NOT_ANSWER),
    ],
    ids=[
        "fresh-and-empty-is-an-answer",
        "fresh-with-rows",
        "no-partition",
        "stale-with-rows-is-degraded",
        "building-with-rows-is-degraded",
        "stale-and-empty-inferred",
        "building-and-empty-inferred",
    ],
)
def test_the_outcome_is_derived_from_rows_and_freshness(freshness, rows, expected):
    """The whole table, including the arm that separates this from `if rows:`.

    `MATCHES` with no rows is an ANSWER — the index was current and the name is
    not there. That single row is the distinction every consumer collapses, and
    it is the one a bool over `rows` gets wrong.
    """
    assert MapRead(rows=rows, status=_status(freshness)).outcome is expected


def test_a_no_partition_read_and_a_fresh_empty_read_do_not_share_an_outcome():
    """Mutation killed: an outcome that is a renaming of `bool(rows)`.

    Both of these carry zero rows. If they agree, the property has added a
    second spelling of a question nobody needed to ask again.
    """
    nothing_there = MapRead(rows=[], status=_status(Freshness.NO_PARTITION)).outcome
    answered_empty = MapRead(rows=[], status=_status(Freshness.MATCHES)).outcome
    assert nothing_there is not answered_empty


def test_the_outcome_docstring_says_why_it_is_not_retrieval_emptiness():
    """Criterion 8 asks for the sentence, because the next author's first
    instinct is to reuse `RetrievalEmptiness` — whose `NO_TERMS` and
    `NO_OVERLAP` have no meaning for a symbol lookup, which has no terms."""
    doc = (MapRead.outcome.__doc__ or "") + (MapOutcome.__doc__ or "")
    assert "RetrievalEmptiness" in doc


def test_the_outcome_enum_is_closed_and_lives_beside_freshness():
    """Beside `Freshness`, in the module that already owns this vocabulary —
    not a third enum module and not a corner of `enums`."""
    assert MapOutcome.__module__ == "loregarden.models.domain.symbol_map_enums"
    assert {member.value for member in MapOutcome} == {
        "answered",
        "degraded",
        "could_not_answer",
    }


def test_every_reader_ships_the_outcome_over_a_real_index(
    session: Session, workspace, refresh_repo: Path
):
    """Not a hand-built `MapStatus`: the real read path, over a real build.

    A property that only ever works on a status a test constructed is isolation
    hiding risk — the derivation runs against whatever `freshness.py` actually
    populates, including the `ParseCoverage` it computes from rows.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    hit = definitions_for(session, workspace.id, refresh_repo, "alpha")
    miss = definitions_for(session, workspace.id, refresh_repo, "no_such_symbol_anywhere")
    assert hit.status.freshness is Freshness.MATCHES
    assert hit.outcome is MapOutcome.ANSWERED
    assert miss.rows == []
    assert miss.outcome is MapOutcome.ANSWERED, (
        "a current index that does not hold the name HAS answered; this is the "
        "assertion that stops a consumer reading the miss as 'no index'"
    )


def test_an_unindexed_checkout_reads_could_not_answer(
    session: Session, workspace, refresh_repo: Path
):
    """The other real arm: no partition at all, no build called."""
    assert partition_for(session, workspace.id, refresh_repo) is None
    read = definitions_for(session, workspace.id, refresh_repo, "alpha")
    assert read.status.freshness is Freshness.NO_PARTITION
    assert read.outcome is MapOutcome.COULD_NOT_ANSWER


# --------------------------------------------------------------------------
# Criterion 9 — the one consumer whose decision turns on the distinction.
# --------------------------------------------------------------------------


@pytest.fixture(name="checkout")
def checkout_fixture(session: Session, make_run, tmp_path: Path) -> RunCheckout:
    """A run standing in a tree with an AGENTS.md task table and one symbol.

    Built here rather than reusing `refresh_repo`: the fallback's observable
    effect is the AGENTS.md row, so the map file is part of the fixture.
    """
    root = _init(tmp_path / "budget")
    _write(root, "pkg/__init__.py", "")
    _write(root, "pkg/alpha.py", "def alpha():\n    return 0\n")
    _write(root, "AGENTS.md", AGENTS_MD)
    _commit(root, "feat: a tree with a map")
    run = make_run()
    run.start_repo_path = str(root)
    session.add(run)
    session.commit()
    return RunCheckout(run=run, root=root)


def test_a_fresh_index_and_no_partition_do_not_take_the_same_branch(
    session: Session, checkout: RunCheckout
):
    """Criterion 9's proof, stated exactly as the spec states it.

    One query, two index states, and today both reach `_named_in_the_map`
    because `if not found:` cannot tell them apart. After the change they must
    differ — whichever way round the implementer decides to spend the fallback.
    """
    unindexed = find_candidates(session, checkout, MAP_QUERY)
    build_symbol_map(session, checkout.run.workspace_id, checkout.root)
    indexed = find_candidates(session, checkout, MAP_QUERY)

    assert [c.path for c in unindexed.candidates] != [c.path for c in indexed.candidates], (
        "`find_candidates` still decides on `if not found:`, so a fresh index "
        "that genuinely lacks the name and a checkout with no index at all "
        "spend the fallback identically"
    )


def test_a_checkout_with_no_index_still_spends_the_fallback(
    session: Session, checkout: RunCheckout
):
    """The direction that must not regress: with nothing to read, AGENTS.md is
    the only answer there is, and withholding it would be a worse miss than the
    one this ticket is fixing."""
    answer = find_candidates(session, checkout, MAP_QUERY)
    assert "pkg/alpha.py" in {c.path for c in answer.candidates}


def test_a_fresh_index_with_no_such_symbol_does_not_spend_the_fallback(
    session: Session, checkout: RunCheckout
):
    """The direction criterion 9 adds. A current index that does not hold the
    name has ANSWERED, and guessing from the task table on top of an answer is
    the collapse the named outcome exists to stop."""
    build_symbol_map(session, checkout.run.workspace_id, checkout.root)
    answer = find_candidates(session, checkout, MAP_QUERY)
    assert answer.candidates == []
    assert answer.did_you_mean == []


def test_a_query_the_index_answers_is_unchanged_by_any_of_this(
    session: Session, checkout: RunCheckout
):
    """Mutation killed: branching on the outcome and dropping the hit path.

    The overwhelmingly common case is a name the index holds. It must still
    come back from the index, with its line, and never from AGENTS.md.
    """
    build_symbol_map(session, checkout.run.workspace_id, checkout.root)
    answer = find_candidates(session, checkout, "alpha")
    assert [c.path for c in answer.candidates] == ["pkg/alpha.py"]
    assert answer.candidates[0].line > 0


def test_brief_is_not_migrated_onto_the_named_outcome():
    """The stated exemption, pinned so it stays stated rather than silent.

    `verified_locations/brief.py`'s three `.rows` reads are explicitly OUT of
    scope: lg-code-knowledge-283 landed it with its own freshness handling and
    its render path carries the verdict separately. Adding a property breaks no
    signature, so the internal posture forces no migration there. If a later
    author migrates it, this test is the place the decision is recorded.
    """
    source = (
        OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services" / "verified_locations" / "brief.py"
    ).read_text(encoding="utf-8")
    assert "MapOutcome" not in source, (
        "brief.py is exempt from criterion 9 by the ticket's own out-of-scope "
        "list; migrating it is a separate decision with a separate reason"
    )
