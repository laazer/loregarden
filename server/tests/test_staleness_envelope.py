"""The staleness envelope on index-derived MCP replies (lg-code-knowledge-304).

Every reply whose rows come out of the symbol map states, in the reply itself,
which commit the index was built from (`index_sha`), how long ago it was built
(`index_age_ms`), the four-valued verdict (`index_state`) and — only when the
indexed sha has diverged from live HEAD — a sentence warning that its line
numbers may be stale (`index_stale_warning`).

Two surfaces carry it and no others: `loregarden_find_code`'s `query` arm
(`services/retrieval_budget.py::find_candidates`) and `loregarden_search_memory`'s
graded reply (`mcp/memory_tools.py::_annotate_search`). The wire contract is
artifact 53e2f97b-362d-4784-940e-441a37bd6e22.

**The two levels of absence are the point of the ticket, so they are pinned
separately throughout.** Envelope keys ABSENT from a reply means nothing in it
came from the index (AC3). Keys PRESENT with `index_stale_warning: null` means
the index was consulted and has not diverged (AC2). A test that only ever
checked "no warning" would pass against an implementation that collapsed the
two, which is the defect this ticket exists to remove.

Repositories are built in fixtures, never in a test body: `xfail` and the call
phase both hide a broken setup, and a fixture failure is an ERROR rather than a
plausible-looking red.
"""

from __future__ import annotations

import ast
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import GroundingVerdict, WorkItemType
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_enums import Freshness
from loregarden.models.domain.symbol_map_tables import SymbolMapFile
from loregarden.services.symbol_map import build_symbol_map
from loregarden.services.symbol_map.freshness import partition_for
from sqlalchemy import text
from sqlmodel import Session, select
from tests.factories import make_agent_run, make_ticket, make_workspace
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.retrieval_fixtures import (  # noqa: F401 - fixtures resolved by name
    make_run_fixture,
    session_fixture,
)
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    FOREIGN_ANCHOR_NAME,
    _commit,
    _git,
    _init,
    _write,
    commit_unindexed_change,
    foreign_grounding_repo_fixture,
    grounding_repo_fixture,
)

#: The four keys, as the wire spells them. Named once here so a census and an
#: absence assertion cannot drift from each other.
ENVELOPE_KEYS = frozenset({"index_sha", "index_age_ms", "index_state", "index_stale_warning"})

#: What `index_sha` says when there is no stamp to report. Eight characters, so
#: it cannot be mistaken for, or collide with, a 40-hex sha.
UNKNOWN = "unknown"

#: Every key `loregarden_find_code`'s query arm returned BEFORE this change,
#: with the type it returned (AC5). Frozen here deliberately: read off
#: `Candidates` at 99c30d2ac6, so a field quietly retyped by the envelope work
#: fails here rather than in whatever agent reads the reply next.
QUERY_ARM_KEYS_BEFORE_304: dict[str, type] = {
    "candidates": list,
    "omitted": int,
    "did_you_mean": list,
    "index_state": str,
    "files_behind": int,
    "documents_remaining": int,
}

WS = "envelope-kb"
FOREIGN_WS = "envelope-elsewhere"


# ==========================================================================
# Fixtures — find_code's query arm
# ==========================================================================


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> tuple[Path, str]:
    """A checkout with one indexable symbol, and the sha it was committed at.

    No AGENTS.md: the task-table fallback (`retrieval_budget.py:146`) would put
    candidates in a reply that found nothing in the index, which is a second
    variable in every assertion below about an unindexed checkout.
    """
    root = _init(tmp_path / "repo")
    _write(root, "pkg/thing.py", "def findable():\n    return 1\n")
    return root, _commit(root, "seed")


@pytest.fixture(name="unmapped_run")
def unmapped_run_fixture(session: Session, make_run, repo):
    """A run standing in the checkout, with NO symbol map built for it."""
    root, _sha = repo
    run = make_run()
    run.start_repo_path = str(root)
    session.add(run)
    session.commit()
    return run


@pytest.fixture(name="run")
def run_fixture(session: Session, unmapped_run, repo):
    """The same run, with this checkout's map built at HEAD."""
    root, _sha = repo
    build_symbol_map(session, unmapped_run.workspace_id, root)
    return unmapped_run


def query(session: Session, run, name: str = "findable") -> dict[str, Any]:
    """One `loregarden_find_code` query-arm call, as an MCP client makes it."""
    return json.loads(
        execute_tool(
            session,
            "loregarden_find_code",
            {"query": name},
            orchestrated=True,
            run_id=run.id,
        )
    )


def envelope(reply: dict[str, Any]) -> dict[str, Any]:
    """Just the four envelope keys of *reply*, in whatever shape they arrived."""
    return {key: reply[key] for key in sorted(ENVELOPE_KEYS) if key in reply}


def live_head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").stdout.strip()


# ==========================================================================
# AC1 / AC2 — the query arm, state by state
# ==========================================================================


def test_a_fresh_query_reply_names_the_sha_the_age_and_no_warning(session, run, repo):
    """AC1 and AC2's `matches` arm.

    The sha is the one the index was BUILT from, which on a fresh index is also
    live HEAD; the diverged test below is what separates the two. The age is an
    int, not a string and not a null: a fresh index was built at a knowable
    moment.

    `index_stale_warning` is asserted PRESENT and None rather than merely
    falsy — an omitted key here is the AC3 spelling for "nothing in this reply
    came from the index", and the two must never read the same.
    """
    _root, sha = repo

    reply = query(session, run)

    assert reply["index_state"] == Freshness.MATCHES.value
    assert reply["index_sha"] == sha
    assert type(reply["index_age_ms"]) is int
    assert reply["index_age_ms"] >= 0
    assert "index_stale_warning" in reply, "absent is AC3's spelling, not AC2's"
    assert reply["index_stale_warning"] is None


def test_a_diverged_reply_names_the_indexed_sha_and_never_live_head(session, run, repo):
    """AC1, AC2 and the whole reason the envelope exists.

    MUTANT THIS KILLS: reporting live HEAD as `index_sha`. A reply that answers
    "which commit was this built from" with the commit the caller is standing
    on is exactly as wrong as no answer at all, and every assertion in the
    fresh test above still passes against it, because there the two shas are
    equal.

    MUTANT THIS KILLS: a warning that names live HEAD. The spec forbids it
    (`retrieval_basis.py` may make no git call and `MapStatus` gains no seventh
    field), so the sentence names the INDEXED sha and `files_behind` carries
    the magnitude.
    """
    root, indexed = repo
    moved = _commit_one_more(root)

    reply = query(session, run)

    assert moved != indexed
    assert reply["index_state"] == Freshness.SHA_MISMATCH.value
    assert reply["index_sha"] == indexed
    assert reply["index_sha"] != moved
    warning = reply["index_stale_warning"]
    assert type(warning) is str and warning.strip(), "a sentence, not an empty string"
    assert indexed in warning, "the warning names the sha the index was built from"
    assert moved not in warning, "live HEAD is files_behind's job, not the sentence's"


@pytest.mark.parametrize(
    "state",
    [Freshness.MATCHES, Freshness.NO_PARTITION, Freshness.BUILDING],
    ids=lambda state: state.value,
)
def test_the_warning_is_an_explicit_null_in_every_state_but_divergence(session, run, repo, state):
    """AC2's second half, over all three non-diverged verdicts at once.

    MUTANT THIS KILLS: `index_stale_warning = sentence if state != "matches"
    else None`. That passes the fresh and diverged tests above and warns about
    staleness on a repository that has no index at all — a sentence naming a
    sha it does not have.
    """
    root, _sha = repo
    _put_in_state(session, run, root, state)

    reply = query(session, run)

    assert reply["index_state"] == state.value
    assert "index_stale_warning" in reply
    assert reply["index_stale_warning"] is None


def test_every_freshness_state_reports_a_distinct_index_state(session, run, repo):
    """AC1's vocabulary, measured rather than asserted in prose.

    MUTANT THIS KILLS: collapsing the verdict to a bool on the way into the
    envelope (`"matches" if fresh else "sha_mismatch"`), which every
    single-state test above still passes.

    Asserted over the WHOLE enum rather than over a list of four, so a member
    added later has to be arrangeable here too. `index_envelope` takes the
    verdict as a raw string, so each new member reaches an MCP reply with no
    edit to this module's subject (lg-code-knowledge-1149, correction C4) —
    this is what proves that rather than assuming it.
    """
    root, _sha = repo
    seen = set()
    for state in (
        Freshness.MATCHES,
        Freshness.NO_PARTITION,
        Freshness.BUILDING,
        *_INTERRUPTED_STATES,
    ):
        _put_in_state(session, run, root, state)
        seen.add(query(session, run)["index_state"])
    _put_in_state(session, run, root, Freshness.MATCHES)
    _commit_one_more(root)
    seen.add(query(session, run)["index_state"])

    assert seen == {state.value for state in Freshness}


def test_a_query_that_found_nothing_still_carries_the_envelope(session, run):
    """A zero hit is an answer FROM the index, so it reports the index's state.

    MUTANT THIS KILLS: stamping the envelope only where there are candidates to
    stamp (`if found: ...`). Every other query-arm test here hits something, so
    all of them pass against it — and the reply that most needs a freshness
    verdict is exactly the empty one, which is the difference between "this
    symbol does not exist" and "this index has not seen your last commit".
    """
    reply = query(session, run, name="no_such_symbol_anywhere")

    assert reply["candidates"] == []
    assert ENVELOPE_KEYS <= set(reply)
    assert reply["index_state"] == Freshness.MATCHES.value
    assert reply["index_stale_warning"] is None


def test_the_age_is_how_old_the_INDEX_is_not_how_old_the_COMMIT_is(session, run, repo):
    """AC1's `index_age_ms`, as the spec's first recorded assumption.

    `MapStatus.age_ms` is `now - partition.built_at` verbatim. The two ages come
    apart for a partition seeded from an ancestor (`refresh.py:205-210`), where
    the indexed commit can be months old while the index itself is seconds old,
    and the question the envelope answers is "how long ago was this line number
    written down".

    MUTANT THIS KILLS: reporting the age of the indexed COMMIT. Here the commit
    is seconds old and the index is stamped three days old, so a commit-age
    implementation returns roughly 0 and passes the `>= 0` assertion in every
    other test. Driven off the stored `built_at` rather than a wait: a real
    clock in a test is both slow and flaky.
    """
    root, _sha = repo
    partition = partition_for(session, run.workspace_id, root)
    assert partition is not None
    partition.built_at = utcnow() - timedelta(days=3)
    session.add(partition)
    session.commit()

    age = query(session, run)["index_age_ms"]

    three_days = 3 * 24 * 60 * 60 * 1000
    assert three_days <= age < three_days + 60_000, (
        "the age of the INDEX, not of the commit it describes"
    )


# ==========================================================================
# AC4 — the unknown stamp, and the two ways to reach it
# ==========================================================================


def test_a_blanked_stamp_reads_as_unknown_with_a_null_age(session, run, repo):
    """AC4's guard, over the one state no writer can produce.

    `symbol_map_tables.py:67` declares `head_sha: str = ""`, so an empty stamp
    is REPRESENTABLE. No writer reaches it: `store.py:217-222` and
    `refresh.py:205-210` are the column's only two writers and both source
    `sources.head_sha`, which raises `UnbornHeadError` rather than storing an
    empty string. The column default alone keeps the state reachable, so this
    test blanks `partition.head_sha` on the row directly rather than driving a
    writer — and must keep doing so. Deleting it because "nothing produces
    this" leaves AC4's guard unchecked, which is how an empty string starts
    being served as a sha.

    MUTANT THIS KILLS: `index_sha = partition.head_sha` with no `or None`. An
    empty string is falsy, so a renderer that tests truthiness looks right,
    while an agent reading the JSON gets `""` where a commit should be.
    MUTANT THIS KILLS: `index_age_ms = status.age_ms` unconditionally. The row
    has a real `built_at`, so the age comes back a plausible positive integer —
    "we indexed something recently" about an index whose commit is unknown.
    """
    root, _sha = repo
    _blank_the_stamp(session, run, root)

    reply = query(session, run)

    assert reply["index_sha"] == UNKNOWN
    assert reply["index_age_ms"] is None, "a 0 age reads as built-just-now"
    assert reply["index_state"] != Freshness.MATCHES.value


def test_an_unknown_sha_is_never_a_stale_warning(session, run, repo):
    """AC2's third sentence: "An index whose sha is unknown is not a stale
    warning."

    This is the collision between AC2's two halves, and the single most likely
    way to get the envelope wrong. A blanked stamp compared against a real HEAD
    lands on SHA_MISMATCH — the one verdict AC2's first half says carries a
    sentence — while AC4 says the sha renders as the literal `unknown`. Read
    off the first half alone, the implementation emits a sentence naming
    `unknown` as though it were a commit. AC2's third sentence settles it: no
    warning.

    MUTANT THIS KILLS: keying the warning on `index_state == "sha_mismatch"`
    alone. Every other test in this file passes against it.
    """
    root, _sha = repo
    _blank_the_stamp(session, run, root)

    reply = query(session, run)

    assert reply["index_state"] == Freshness.SHA_MISMATCH.value
    assert reply["index_sha"] == UNKNOWN
    assert reply["index_stale_warning"] is None
    assert "index_stale_warning" in reply


def test_no_partition_reads_as_unknown_and_warns_about_nothing(session, unmapped_run, repo):
    """AC4's other arm, reached the way production reaches it: no map built.

    Not merely "no warning" — the sha and the age must BOTH say unknown. An
    implementation that reported `index_sha: ""` and `index_age_ms: 0` here
    tells an agent the index is a freshly-built one of the empty commit.
    """
    reply = query(session, unmapped_run)

    assert reply["index_state"] == Freshness.NO_PARTITION.value
    assert reply["index_sha"] == UNKNOWN
    assert reply["index_age_ms"] is None
    assert reply["index_stale_warning"] is None


def test_the_unknown_literal_cannot_be_mistaken_for_a_sha(session, unmapped_run):
    """AC4's "never as a sha". A 40-hex placeholder, or an empty string, or a
    null would each be a value some consumer reads as a commit; `unknown` is
    none of those and is not hex."""
    sha = query(session, unmapped_run)["index_sha"]

    assert sha == UNKNOWN
    assert len(sha) != 40
    assert not all(char in "0123456789abcdef" for char in sha)


# ==========================================================================
# AC5 — additive: nothing the two replies carried before changes
# ==========================================================================


def test_every_key_the_query_arm_returned_before_is_still_there_with_its_type(session, run):
    """AC5. The envelope ADDS; it replaces nothing and retypes nothing.

    MUTANT THIS KILLS: folding `index_state` into a nested object, or retyping
    `files_behind` to `int | None` to match `index_age_ms`. Both leave every
    envelope assertion in this file green and break the readers that exist.
    """
    reply = query(session, run)

    for key, kind in QUERY_ARM_KEYS_BEFORE_304.items():
        assert key in reply, f"{key} was in this reply before 304"
        assert type(reply[key]) is kind, f"{key} changed type"
    assert ENVELOPE_KEYS <= set(reply), "and the four new keys beside them"


def test_index_state_and_files_behind_keep_their_values_through_a_divergence(session, run, repo):
    """AC5's "values are unchanged", measured where a change would show.

    `files_behind` is 0 while fresh and counts paths once diverged; `index_state`
    carries the same vocabulary it carried before. An implementation that
    rebuilt these two out of the new envelope instead of leaving them alone
    would most likely get the count wrong here, where it is not 0.
    """
    root, _sha = repo
    fresh = query(session, run)
    assert (fresh["index_state"], fresh["files_behind"]) == (Freshness.MATCHES.value, 0)

    _commit_one_more(root)
    diverged = query(session, run)

    assert diverged["index_state"] == Freshness.SHA_MISMATCH.value
    assert diverged["files_behind"] == 1, "the one path the commit added"


def test_the_envelope_is_identical_on_two_identical_calls(session, run):
    """Determinism. Same checkout, same index, same answer — apart from the age,
    which is a clock reading and is asserted as monotonic instead.

    MUTANT THIS KILLS: deriving the sha from something that is not the stored
    stamp (a `rev-parse` at reply time, an iteration-ordered lookup), which can
    agree with the stamp on the first call and not the second.
    """
    first = query(session, run)
    second = query(session, run)

    assert first["index_sha"] == second["index_sha"]
    assert first["index_state"] == second["index_state"]
    assert first["index_stale_warning"] == second["index_stale_warning"]
    assert second["index_age_ms"] >= first["index_age_ms"], "age never runs backwards"


# ==========================================================================
# AC3 — no reply without index-derived rows carries any envelope key
# ==========================================================================


def test_the_read_arm_carries_no_envelope_key(session, run):
    """AC3 and the ticket's out-of-scope list. `Documents` opens files off disk;
    there is no index for it to be stale against, so it carries nothing.

    MUTANT THIS KILLS: stamping the envelope in `execute_tool`'s `find_code`
    handler rather than in `find_candidates`, which would put it on both arms
    of one tool and make `index_state` a claim about a read that never touched
    the index.
    """
    reply = json.loads(
        execute_tool(
            session,
            "loregarden_find_code",
            {"read": ["pkg/thing.py"]},
            orchestrated=True,
            run_id=run.id,
        )
    )

    assert reply["documents"], "the read arm did answer, so its absence is meaningful"
    assert not ENVELOPE_KEYS & set(reply)


def test_a_database_backed_reply_carries_no_envelope_key(session, run):
    """AC6's witness: `loregarden_search_prior_work`.

    The nearest neighbour rather than an arbitrary tool — it shares
    `retrieval_basis.envelope_partial` with `search_memory`, so an envelope
    leaking into the shared builder's callers surfaces here first. Its rows come
    from the tickets table and have no index sha to be stale against.
    """
    reply = json.loads(
        execute_tool(
            session,
            "loregarden_search_prior_work",
            {"query": "a staleness envelope on index derived replies"},
            orchestrated=True,
            run_id=run.id,
        )
    )

    assert "basis" in reply, "the reply did arrive, so its absence is meaningful"
    assert not ENVELOPE_KEYS & set(reply)
    assert not ENVELOPE_KEYS & set(reply.get("partial") or {})


# ==========================================================================
# AC3 / AC4 as a census — proven over the source, not by invoking every tool
# ==========================================================================

#: The package the census covers. `OWN_CHECKOUT_ROOT` rather than `REPO_ROOT`:
#: the source being censused and this test ship in the same branch, and
#: following a `LOREGARDEN_REPO_ROOT` override would census the primary
#: checkout — where this ticket's code does not exist yet, so the census would
#: pass by reading the wrong tree.
SERVER_PACKAGE = OWN_CHECKOUT_ROOT / "server" / "loregarden"

#: Where the four key literals may be spelled, and where `index_envelope` may
#: be called from. Relative to `SERVER_PACKAGE`.
THE_ONE_PRODUCER = "services/retrieval_basis.py"
THE_TWO_CALL_SITES = frozenset({"services/retrieval_budget.py", "mcp/memory_tools.py"})
THE_ONE_ACCESSOR = "services/symbol_map/freshness.py"


@pytest.fixture(name="sources", scope="module")
def sources_fixture() -> dict[str, str]:
    """Every module under `server/loregarden/`, read once for the whole module.

    Text, not syntax trees: each census below filters on a substring first and
    parses only the handful of files that could possibly match. Parsing ~1,000
    modules per test is the shape that puts a scanning test over CI's per-test
    ceiling.
    """
    return {
        path.relative_to(SERVER_PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in SERVER_PACKAGE.rglob("*.py")
    }


def _str_constants(source: str) -> set[str]:
    return {
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and type(node.value) is str
    }


def _called_names(source: str) -> list[str]:
    return [
        node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
    ]


def test_the_four_keys_are_spelled_in_exactly_one_module(sources):
    """AC3, as a census. No stage can invoke every MCP tool inside its turn, so
    "no third surface gains one without a decision" is proven at the producer.

    MUTANT THIS KILLS: a second surface that hand-builds the same four keys
    instead of calling `index_envelope`. Its reply would look right to any test
    that reads it, and the two spellings would drift the first time the
    vocabulary changed.

    Matched on the whole constant, never as a substring: `mcp/retrieval_tools.py`
    mentions `index_state` inside a tool DESCRIPTION, which is prose about the
    key rather than a second producer of it.
    """
    spelling = {
        path: sorted(ENVELOPE_KEYS & _str_constants(text))
        for path, text in sources.items()
        if any(key in text for key in ENVELOPE_KEYS)
    }
    producers = {path for path, keys in spelling.items() if keys}

    assert producers == {THE_ONE_PRODUCER}, (
        f"the four key literals must be produced in {THE_ONE_PRODUCER} alone; "
        f"found {sorted(producers)}"
    )
    assert set(spelling[THE_ONE_PRODUCER]) == ENVELOPE_KEYS, "and all four of them there"


def test_index_envelope_is_called_from_exactly_two_sites(sources):
    """AC3's second half. Two surfaces are index-derived; a third calling this
    is a decision somebody has to make, and this test is where it gets made."""
    callers = {
        path
        for path, text in sources.items()
        if "index_envelope" in text and "index_envelope" in _called_names(text)
    }

    assert callers == THE_TWO_CALL_SITES, (
        f"index_envelope is called from {sorted(THE_TWO_CALL_SITES)} and nowhere "
        f"else; found {sorted(callers)}"
    )


def test_the_indexed_sha_is_populated_only_inside_status_for(sources):
    """AC4's "only through MapStatus.indexed_sha, populated only in
    freshness.status_for".

    MUTANT THIS KILLS: a second derivation of the stamp somewhere convenient —
    a `partition.head_sha` read in `memory_tools`, a `MapStatus` rebuilt with a
    sha of its own in `retrieval_budget`. Both would leave every reply
    assertion above green while giving one fact two sources that can disagree.

    Censused on `MapStatus(...)` construction rather than on the bare keyword
    name: `SymbolMapFile` ALREADY has a column called `indexed_sha` (the
    per-file stamp, written at `store.py:318`), so a census keyed on the
    identifier alone matches the writer and says nothing about the status
    value. The two are different facts with the same name, and only the second
    is what a reply reads.
    """

    def constructors(text: str) -> list[ast.Call]:
        return [
            node
            for node in ast.walk(ast.parse(text))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "MapStatus"
        ]

    building = {
        path for path, text in sources.items() if "MapStatus(" in text and constructors(text)
    }
    assert building == {THE_ONE_ACCESSOR}, (
        f"MapStatus is constructed in {THE_ONE_ACCESSOR} alone; found {sorted(building)}"
    )

    tree = ast.parse(sources[THE_ONE_ACCESSOR])
    (status_for,) = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "status_for"
    ]
    inside = constructors(ast.unparse(status_for))
    assert len(inside) == len(constructors(sources[THE_ONE_ACCESSOR])) == 4, (
        "four arms, all of them inside status_for"
    )
    assert all(any(keyword.arg == "indexed_sha" for keyword in call.keywords) for call in inside), (
        "every arm decides the sha; a default would let one inherit a claim it never read"
    )


def test_no_envelope_surface_derives_a_sha_of_its_own(sources):
    """The spec's first constraint: "No surface reads partition.head_sha, nor
    calls sources.head_sha, itself."

    `freshness.py` is the one module holding both the partition and the live
    comparison; a surface that reached around it would be a second answer to
    "which commit is this" in the same process.
    """
    for path in sorted(THE_TWO_CALL_SITES | {THE_ONE_PRODUCER}):
        assert "head_sha" not in sources[path], (
            f"{path} must take the stamp from MapStatus.indexed_sha, not derive one"
        )


# ==========================================================================
# AC8 — the enum's stale promise
# ==========================================================================


def test_the_freshness_docstring_no_longer_promises_working_tree_dirty():
    """AC8. `symbol_map_enums.py:77` said "304 adds `WORKING_TREE_DIRTY` here".

    It does not and by AC2 cannot: the envelope compares an indexed sha against
    live HEAD, and a sha comparison cannot see uncommitted edits —
    `test_verified_locations_grep.py:286-290` pins MATCHES on a dirty tree. The
    pointer is corrected rather than fulfilled, so a later reader does not go
    looking for a fifth verdict this ticket was supposed to have left behind.
    """
    doc = Freshness.__doc__ or ""

    assert "WORKING_TREE_DIRTY" not in doc
    assert "304" not in doc, "the stale pointer is removed, not reworded around"
    assert [member.value for member in Freshness] == [
        "matches",
        "sha_mismatch",
        "no_partition",
        "building",
        # Two more on the BUILD-STATE axis, not a fifth comparison
        # (lg-code-knowledge-1149). The argument this test guards is about the
        # comparison axis: a sha against live HEAD cannot see an uncommitted
        # edit, so `WORKING_TREE_DIRTY` is still not a member and this list
        # still refuses one.
        "interrupted",
        "interrupted_after_publishing",
    ]


# ==========================================================================
# Fixtures — search_memory's graded reply
# ==========================================================================


@pytest.fixture(name="vault")
def vault_fixture(tmp_path, monkeypatch) -> Path:
    """A vault and a graph of this module's own, so nothing reaches iCloud."""
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr("loregarden.config.settings.obsidian_vault_dir", str(vault))
    monkeypatch.setattr(
        "loregarden.config.settings.memory_sqlite_url",
        f"sqlite:///{tmp_path / 'memory.db'}",
    )
    return vault


@pytest.fixture(name="graded_world")
def graded_world_fixture(session: Session, vault, grounding_repo):
    """A workspace rooted at the grounding repo, with its map built.

    `_annotate_search` resolves the checkout through the RUN (run -> ticket ->
    workspace repo path), never through the `workspace_slug` argument, so the
    run and the ticket are both required for a reply to be graded at all.
    """
    workspace = make_workspace(session, slug=WS, repo_path=str(grounding_repo))
    ticket = make_ticket(session, workspace_id=workspace.id, external_id=f"{WS}-1")
    run = make_agent_run(session, workspace_id=workspace.id, ticket_id=ticket.id, run_code="RENV")
    build_symbol_map(session, workspace.id, grounding_repo)
    return session, workspace, ticket, run


@pytest.fixture(name="foreign_world")
def foreign_world_fixture(graded_world, foreign_grounding_repo):
    """The graded world, plus a second workspace with a checkout and map of its
    own, holding one anchorable symbol this one does not.

    The asymmetry is the point: an anchor both checkouts share grades GROUNDED
    against either and proves nothing about which partition was consulted.
    """
    session, workspace, ticket, run = graded_world
    other = make_workspace(session, slug=FOREIGN_WS, repo_path=str(foreign_grounding_repo))
    build_symbol_map(session, other.id, foreign_grounding_repo)
    initiative = make_ticket(
        session,
        workspace_id=None,
        external_id=f"{WS}-init",
        title="Shared",
        work_item_type=WorkItemType.INITIATIVE,
    )
    ticket.parent_ticket_id = initiative.id
    session.add(ticket)
    other_ticket = make_ticket(
        session,
        workspace_id=other.id,
        external_id=f"{FOREIGN_WS}-1",
        parent_ticket_id=initiative.id,
    )
    other_run = make_agent_run(
        session, workspace_id=other.id, ticket_id=other_ticket.id, run_code="RENV-OTHER"
    )
    session.commit()
    return session, ticket, run, other_run


def remember(session: Session, run, *, anchors: str = "", workspace_slug: str = WS) -> None:
    """One memory, written through the real tool.

    Planted rows are CORRUPT to `claim_verdicts`, which reads `anchors_json`
    through `decode_anchors`: a hand-built list produces UNVERIFIABLE with no
    checks, so a planted hit would make these tests pass for a reason that has
    nothing to do with the partition.
    """
    arguments: dict[str, Any] = {
        "title": f"A claim {anchors or 'with no anchors'}",
        "body": "It says so.",
        "workspace_slug": workspace_slug,
    }
    if anchors:
        arguments["anchors"] = anchors
    execute_tool(session, "loregarden_upsert_memory", arguments, run_id=run.id)


def search(session: Session, run, *, ticket_id: str = "") -> dict[str, Any]:
    arguments: dict[str, Any] = {"query": "claim", "workspace_slug": WS}
    if ticket_id:
        arguments["ticket_id"] = ticket_id
    return json.loads(execute_tool(session, "loregarden_search_memory", arguments, run_id=run.id))


# ==========================================================================
# AC1 — search_memory, present exactly when the reply was graded
# ==========================================================================


def test_a_graded_reply_carries_all_four_keys_at_top_level(graded_world):
    """AC1 on the second surface. Four top-level keys beside `basis`,
    `partial` and `verdict` — not nested: `Candidates` already spells freshness
    inline, and a nested object would put a second `index_state` in the same
    payload as the first.
    """
    session, _workspace, _ticket, run = graded_world
    remember(session, run, anchors="pkg.alpha.steady")

    reply = search(session, run)

    [hit] = reply["graph"]
    assert hit["grounding"]["verdict"] == GroundingVerdict.GROUNDED.value, "it was graded"
    assert ENVELOPE_KEYS <= set(reply)
    assert reply["index_state"] == Freshness.MATCHES.value
    assert type(reply["index_sha"]) is str and len(reply["index_sha"]) == 40
    assert type(reply["index_age_ms"]) is int
    assert reply["index_stale_warning"] is None


def test_an_ungraded_reply_carries_no_envelope_key(graded_world):
    """AC1's "present exactly when" and AC3 together, in one tool.

    A reply whose hits carry no anchors returns at `memory_tools.py:383-385`
    before any partition is consulted. Nothing in it came from the index, so it
    carries no envelope — not even one saying `matches`.

    MUTANT THIS KILLS: computing the envelope at the top of `_annotate_search`,
    or in `_search_envelope`, which would stamp every `search_memory` reply
    including the ones that never looked at the index.
    """
    session, _workspace, _ticket, run = graded_world
    remember(session, run)

    reply = search(session, run)

    [hit] = reply["graph"]
    assert "grounding" not in hit, "nothing here was graded"
    assert not ENVELOPE_KEYS & set(reply)


def test_grading_a_reply_adds_the_envelope_and_nothing_else(graded_world):
    """AC5 on `search_memory`, measured against the ungraded reply's own shape.

    "Every key the reply returned before is present afterwards" has no
    before-and-after to compare within one commit, so the ungraded arm — which
    this ticket leaves untouched — stands in for it: the graded reply's keys
    are exactly the ungraded reply's keys plus the four.

    MUTANT THIS KILLS: the envelope replacing, renaming or nesting an existing
    top-level field on the way in.
    """
    session, _workspace, _ticket, run = graded_world
    remember(session, run)
    ungraded = set(search(session, run))

    remember(session, run, anchors="pkg.alpha.steady")
    graded = set(search(session, run))

    assert graded == ungraded | ENVELOPE_KEYS


def test_the_per_hit_grounding_block_is_untouched_by_the_envelope(graded_world):
    """AC5's other half: the envelope is a REPLY-level fact and changes no hit.

    Pinned on the block's full content rather than its presence — an envelope
    built by re-deriving the status could plausibly also re-derive, and lose,
    the location an agent needs to open.
    """
    session, _workspace, _ticket, run = graded_world
    remember(session, run, anchors="pkg.alpha.steady")

    [hit] = search(session, run)["graph"]

    grounding = hit["grounding"]
    assert grounding["verdict"] == GroundingVerdict.GROUNDED.value
    assert [anchor["qualified_name"] for anchor in grounding["anchors"]] == ["pkg.alpha.steady"]
    assert grounding["anchors"][0]["location"] == "pkg/alpha.py:1"
    assert not ENVELOPE_KEYS & set(grounding), "the envelope is reply-level, not per-hit"


def test_a_diverged_checkout_warns_on_the_graded_reply_too(graded_world, grounding_repo):
    """AC1's "same key names, types and vocabulary on both".

    MUTANT THIS KILLS: hardcoding `index_state: "matches"` on `search_memory`,
    which passes the fresh test above. This is the state an agent actually
    meets mid-run — it committed something, and the index now describes the
    tree it was standing on a minute ago.
    """
    session, _workspace, _ticket, run = graded_world
    remember(session, run, anchors="pkg.alpha.steady")
    indexed = _indexed_stamp(session, run, grounding_repo)
    moved = commit_unindexed_change(grounding_repo)

    reply = search(session, run)

    assert moved != indexed
    assert reply["index_state"] == Freshness.SHA_MISMATCH.value
    assert reply["index_sha"] == indexed
    assert indexed in (reply["index_stale_warning"] or "")
    assert moved not in (reply["index_stale_warning"] or "")


def test_a_reply_whose_anchored_hits_are_all_foreign_carries_no_envelope(foreign_world):
    """The spec's `present_exactly_when`, at its one genuinely ambiguous edge.

    "The reply had anchored hits" is NOT the condition. A reply whose anchored
    hits all came out of another workspace never calls `claim_verdicts`
    (`memory_tools.py:386-394` routes every one of them to the foreign reason),
    so no partition is consulted and there is nothing for an envelope to
    describe.

    MUTANT THIS KILLS: keying the envelope on `anchored` rather than on the
    branch that calls `claim_verdicts`. It passes every other search_memory
    test here and stamps a freshness verdict on a reply that read no index.
    """
    session, ticket, run, other_run = foreign_world
    remember(session, other_run, anchors=FOREIGN_ANCHOR_NAME, workspace_slug=FOREIGN_WS)

    reply = search(session, run, ticket_id=ticket.external_id)

    [hit] = reply["graph"]
    assert hit["grounding"]["verdict"] == GroundingVerdict.UNVERIFIABLE.value
    assert FOREIGN_WS in hit["grounding"]["reason"], (
        "the foreign route was taken, so no partition was consulted"
    )
    assert not ENVELOPE_KEYS & set(reply)


def test_both_surfaces_spell_one_fact_one_way(session, run, graded_world):
    """AC1's parity requirement, as a comparison rather than two assertions.

    Same keys, same types, same vocabulary, from two independently-wired
    surfaces over two different fresh checkouts. Two correct-looking surfaces
    that disagree about whether the key is `index_sha` or `indexed_sha`, or
    about whether the age is an int or a float, is exactly what a single shared
    producer exists to prevent.
    """
    memory_session, _workspace, _ticket, memory_run = graded_world
    remember(memory_session, memory_run, anchors="pkg.alpha.steady")

    from_find_code = envelope(query(session, run))
    from_search_memory = envelope(search(memory_session, memory_run))

    assert set(from_find_code) == set(from_search_memory) == set(ENVELOPE_KEYS)
    assert {key: type(value) for key, value in from_find_code.items()} == {
        key: type(value) for key, value in from_search_memory.items()
    }
    assert from_find_code["index_state"] == from_search_memory["index_state"]


# ==========================================================================
# Helpers. Every one of them manipulates the index's STATE, never a reply.
# ==========================================================================


def _commit_one_more(root: Path) -> str:
    """One commit the index has not seen, so the verdict becomes SHA_MISMATCH."""
    _write(root, "pkg/later.py", "def added_later():\n    return 2\n")
    return _commit(root, "feat: a commit the index has not seen")


def _rebuild(session: Session, run, root: Path):
    build_symbol_map(session, run.workspace_id, root)
    partition = partition_for(session, run.workspace_id, root)
    assert partition is not None, "the fixture built no partition"
    return partition


def _indexed_stamp(session: Session, run, root: Path) -> str:
    """The sha on the partition row — the fact the envelope is supposed to report."""
    partition = partition_for(session, run.workspace_id, root)
    assert partition is not None
    return partition.head_sha


def _blank_the_stamp(session: Session, run, root: Path) -> None:
    """Write the one value only the column default can produce.

    See `test_a_blanked_stamp_reads_as_unknown_with_a_null_age` for why this is
    done on the row rather than through a writer.
    """
    partition = partition_for(session, run.workspace_id, root)
    assert partition is not None
    partition.head_sha = ""
    session.add(partition)
    session.commit()


def _drop_partition(session: Session, run, root: Path) -> None:
    """Remove this checkout's partition and the rows that hang off it.

    Children first: the schema's foreign keys refuse a parent with rows
    pointing at it, and a refused delete would leave the partition in place and
    this test asserting NO_PARTITION against a map that is still there.
    """
    partition = partition_for(session, run.workspace_id, root)
    if partition is None:
        return
    for file_row in session.exec(
        select(SymbolMapFile).where(SymbolMapFile.partition_id == partition.id)
    ).all():
        session.delete(file_row)
    session.delete(partition)
    session.commit()


#: The build-state verdicts a stamp older than the liveness window produces
#: (lg-code-knowledge-1149). They ride into `index_state` through the same
#: raw-string seam the other four do, with no edit to `index_envelope`.
_INTERRUPTED_STATES = (Freshness.INTERRUPTED, Freshness.INTERRUPTED_AFTER_PUBLISHING)


def _put_in_state(session: Session, run, root: Path, state: Freshness) -> None:
    """Leave this checkout's index in *state*, whatever it is in now."""
    from loregarden.services.symbol_map.refresh import INTERRUPTED_REFRESH_AFTER

    if state is Freshness.NO_PARTITION:
        _drop_partition(session, run, root)
        return
    partition = _rebuild(session, run, root)
    if state is Freshness.BUILDING:
        partition.refresh_started_at = utcnow()
    elif state in _INTERRUPTED_STATES:
        # Past the window, so the writer that stamped it is taken to be gone.
        # Which of the two it is comes from the rows: a partition holding a
        # committed generation published something, one holding none did not.
        partition.refresh_started_at = (
            utcnow() - INTERRUPTED_REFRESH_AFTER - timedelta(seconds=1)
        ).replace(tzinfo=None)
        if state is Freshness.INTERRUPTED:
            session.execute(
                text("DELETE FROM symbol_map_checkout_files WHERE partition_id = :pid"),
                {"pid": partition.id},
            )
    else:
        partition.refresh_started_at = None
    session.add(partition)
    session.commit()
