"""C7 and C8: the query tells "nothing matched" apart from "could not look".

This is the ticket's thesis asserted directly. `lor-what-new-67` records 40-odd
hand-written modals; the generator in `test_block_catalog_generator.py` is what
makes the answer available, and this module is what stops the answer being a
lie. Six distinct facts can produce an empty `entries` list here — matched
nothing, no library workspace row, a `repo_path` that is not a directory, and
each of `build_catalog`'s three unreadable roots — and every one of them reads
as "build it yourself" unless the reply says which it was.

The failure direction that costs the most is the REVERSE of the obvious one: an
unreadable path reporting "nothing exists". So every failure case here asserts
what the reply must NOT say, not only what it does.
"""

from __future__ import annotations

import pytest
from block_catalog_fixtures import (
    LIBRARY_WORKSPACE_SLUG,
    STANDARD_MODULES,
    catalog_module,
    kit_subdir,
    lookup_module,
    symbol,
    write_kit,
)
from loregarden.models.domain import Workspace
from loregarden.models.domain.memory_enums import MemoryStoreState, RetrievalEmptiness
from loregarden.services.retrieval_basis import RetrievalBasis
from sqlmodel import Session

#: The leg these tests read the store state off. One leg, named, because the
#: basis type already carries `legs` and a parallel field is the defect
#: `services/retrieval_basis.py` was written against.
LIBRARY_LEG = "library"


def _look_up(session, **kwargs):
    return symbol(lookup_module(), "look_up_blocks", "R2")(session, **kwargs)


def _library_workspace(session: Session, repo_root) -> Workspace:
    workspace = Workspace(slug=LIBRARY_WORKSPACE_SLUG, name="lore-eden", repo_path=str(repo_root))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _registered_kit(session: Session, repo, *, modules=None, **kit_kwargs) -> Session:
    """Register `repo` as the library workspace and write a kit inside it.

    Built as a plain filesystem tree and a real row, not a mock: the unit under
    test is a workspace row resolving to a path resolving to an export map, and
    a mocked `build_catalog` would leave all three seams untested.
    """
    subdir = kit_subdir()
    kit = repo / subdir if subdir else repo
    kit.mkdir(parents=True, exist_ok=True)
    write_kit(kit, modules=STANDARD_MODULES if modules is None else modules, **kit_kwargs)
    _library_workspace(session, repo)
    return session


@pytest.fixture(name="readable_library")
def readable_library_fixture(db_session: Session, tmp_path) -> Session:
    """A registered library workspace whose kit the generator can read."""
    return _registered_kit(db_session, tmp_path / "lore-eden")


# ---- C7, case 1: read and matched ----------------------------------------------------


def test_a_read_and_matched_reply_says_so_and_carries_its_basis(readable_library):
    reply = _look_up(readable_library, query="confirm dialog")

    assert reply["entries"], "the fixture kit declares `confirm dialog` on ConfirmDialog"
    basis = reply["basis"]
    assert isinstance(basis, RetrievalBasis), f"basis must be the shared type; got {type(basis)}"
    assert basis.emptiness is RetrievalEmptiness.MATCHED
    assert basis.legs[LIBRARY_LEG] is MemoryStoreState.READ
    assert basis.corpus_total > 0


def test_an_unfiltered_ask_returns_the_whole_inventory(readable_library):
    """C7 — "an agent can ask what the library provides" with no query at all.

    KILLS: an implementation that requires a query and answers `[]` for the
    empty one. The first question an agent asks is "what is there", and a
    tokenise-to-nothing path that returns empty is the `NO_TERMS` collapse
    `RetrievalEmptiness` was built for — reported here as a full read, because
    no query means no narrowing, not no corpus.
    """
    reply = _look_up(readable_library)

    assert {entry.name for entry in reply["entries"]} >= {"ConfirmDialog", "Thing", "SplitPane"}
    assert reply["basis"].emptiness is RetrievalEmptiness.MATCHED


# ---- C7, case 2: read, and nothing matched -------------------------------------------


def test_nothing_matched_is_reported_with_a_corpus_total_above_zero(readable_library):
    """C7, case 2 — the honest empty, and the ONLY one allowed to say so.

    `corpus_total > 0` is what makes it honest: it says the library was read and
    holds N blocks, none of which answer this. An empty answer with a zero
    corpus carries no information either way, which is the sentence
    `ZERO_CORPUS_CARRIES_NO_INFORMATION` already puts on every reply.
    """
    reply = _look_up(readable_library, query="undo redo log")

    assert reply["entries"] == []
    basis = reply["basis"]
    assert basis.emptiness is RetrievalEmptiness.NO_OVERLAP
    assert basis.corpus_total > 0, (
        "the library was read and holds blocks; a zero corpus here would make a real "
        "'nothing matched' indistinguishable from 'nothing was read'"
    )
    assert basis.legs[LIBRARY_LEG] is MemoryStoreState.READ
    assert reply["reason"] == "", "nothing failed, so there is no failure to report"


# ---- C7, cases 3 and 4: could not look ----------------------------------------------


def test_an_absent_library_workspace_row_is_never_spelled_as_nothing_matched(db_session):
    """C7, case 3 — the most expensive failure reading as the cheapest.

    KILLS: `workspace = ...; if not workspace: return {"entries": [], ...}` with
    the same basis the matched-nothing path uses. An agent reads "no such block"
    and writes the 41st modal, and nothing anywhere records that the library was
    never opened.
    """
    reply = _look_up(db_session, query="confirm dialog")

    basis = reply["basis"]
    assert basis.emptiness is RetrievalEmptiness.UNRESOLVED_SCOPE, (
        f"an unregistered library is an unresolved scope, not {basis.emptiness}"
    )
    assert basis.emptiness is not RetrievalEmptiness.NO_OVERLAP
    assert basis.corpus_total == 0, "nothing was read, so nothing can be counted"
    assert basis.legs[LIBRARY_LEG] is MemoryStoreState.UNCONFIGURED
    assert LIBRARY_WORKSPACE_SLUG in reply["reason"], (
        f"the reason must name the workspace row that is missing; got {reply['reason']!r}"
    )


def test_a_repo_path_that_is_not_a_directory_is_reported_as_a_failed_read(db_session, tmp_path):
    """C7, case 4 — a registered row pointing at a file, or at nothing.

    Distinguished from case 3 by its leg: the row EXISTS, so the operator's
    problem is the path, not the registration. Collapsing the two sends whoever
    reads the basis to the wrong fix.
    """
    not_a_directory = tmp_path / "lore-eden-is-a-file"
    not_a_directory.write_text("", encoding="utf-8")
    _library_workspace(db_session, not_a_directory)

    reply = _look_up(db_session, query="confirm dialog")

    basis = reply["basis"]
    assert basis.emptiness is RetrievalEmptiness.STORE_UNAVAILABLE
    assert basis.legs[LIBRARY_LEG] is MemoryStoreState.ERRORED, (
        "the row is registered, so the leg is errored and not unconfigured — the two "
        "name different fixes"
    )
    assert basis.corpus_total == 0
    assert reply["reason"], "a failed read must say what failed"


def test_cases_three_and_four_are_distinguishable_from_each_other(db_session, tmp_path):
    """C7 — "four cases are named in the result", asserted as four DISTINCT names.

    KILLS: an implementation that maps every failure onto one value. Each of the
    four tests above passes on its own against a constant; only comparing them
    catches it.
    """
    absent = _look_up(db_session, query="confirm dialog")

    broken_path = tmp_path / "gone"
    _library_workspace(db_session, broken_path)
    unreadable = _look_up(db_session, query="confirm dialog")

    assert (absent["basis"].emptiness, absent["basis"].legs[LIBRARY_LEG]) != (
        unreadable["basis"].emptiness,
        unreadable["basis"].legs[LIBRARY_LEG],
    ), "an unregistered library and a broken path report identically"


# ---- C7: the three CatalogUnreadable roots, driven through the adapter -----------------


@pytest.mark.parametrize(
    "case",
    ["missing_package_json", "no_main", "main_not_there"],
    ids=["no-package-json", "no-main-key", "main-points-at-nothing"],
)
def test_each_unreadable_root_becomes_a_reported_failure_and_not_an_exception(
    db_session, tmp_path, case
):
    """C7's last clause — "the adapter neither raises nor returns a bare empty
    list for any of build_catalog's three unreadable roots".

    KILLS, in both directions: an adapter with no `except CatalogUnreadable`
    (the exception reaches the MCP layer as a transport error, which C9 forbids
    by name), and one with `except CatalogUnreadable: return []` (the exception
    is swallowed into the denial the ticket exists against). The reply must be
    neither.
    """
    repo = tmp_path / case
    subdir = kit_subdir()
    kit = repo / subdir if subdir else repo
    kit.mkdir(parents=True)
    if case == "missing_package_json":
        (kit / "src").mkdir()
        _library_workspace(db_session, repo)
    elif case == "no_main":
        _registered_kit(
            db_session, repo, main=None, modules={"src/index.ts": "export const A = 1;\n"}
        )
    else:
        _registered_kit(db_session, repo, main="src/index.ts", modules={})

    reply = _look_up(db_session, query="confirm dialog")

    assert reply["entries"] == []
    assert reply["basis"].emptiness is RetrievalEmptiness.STORE_UNAVAILABLE, (
        f"{case} was reported as {reply['basis'].emptiness}, which is a claim about the "
        "library rather than about the read"
    )
    assert reply["reason"], f"{case} produced an empty list with no stated reason"
    assert reply["basis"].legs[LIBRARY_LEG] is MemoryStoreState.ERRORED


def test_the_adapter_never_raises_whatever_the_generator_does(db_session, tmp_path, monkeypatch):
    """C7 — "never raises", asserted against a failure the three roots do not cover.

    KILLS: an `except CatalogUnreadable` that is narrower than reality. A
    `PermissionError`, a decode error on a module, an `OSError` from an evicted
    iCloud file — each walks straight out of a bare-typed handler. The contract
    is a reported failure for EVERY failure, so the catch has to be total and
    say so (`no silent failures`: a failure-carrying result, logged).
    """
    _registered_kit(db_session, tmp_path / "lore-eden")

    def exploding(_root):
        raise PermissionError("the kit directory is not readable")

    monkeypatch.setattr(lookup_module(), "build_catalog", exploding)

    reply = _look_up(db_session, query="confirm dialog")

    assert reply["entries"] == []
    assert reply["basis"].emptiness is RetrievalEmptiness.STORE_UNAVAILABLE
    assert reply["reason"], "an unexpected failure is still a failure that must be reported"


# ---- C7, C1: every reply carries a basis, empty or not --------------------------------


@pytest.mark.parametrize("query", ["", "confirm dialog", "nothing like this exists"])
def test_every_reply_carries_a_basis(readable_library, query):
    """C7's first clause. KILLS: a basis attached only to empty replies, which is
    how a reader learns to infer emptiness from the length of a list again.
    """
    reply = _look_up(readable_library, query=query)

    assert isinstance(reply["basis"], RetrievalBasis)
    assert set(reply) == {"entries", "basis", "reason"}, (
        f"the reply's shape is the contract the MCP tool serialises; got {sorted(reply)}"
    )


def test_no_second_basis_type_was_written():
    """The spec's out-of-scope line, asserted: "a parallel basis is the defect it
    was built against".

    KILLS: a `BlockCatalogBasis` dataclass that carries the same three counts and
    drifts from `RetrievalBasis` on the next change to either.
    """
    module = lookup_module()
    parallel = [
        name
        for name in dir(module)
        if name.endswith("Basis") and getattr(module, name, None) is not RetrievalBasis
    ]

    assert parallel == [], f"a second basis type was written: {parallel}"


# ---- C8: narrowing is by word, not by substring ---------------------------------------


def test_page_numbers_does_not_match_numbered_list(db_session, tmp_path):
    """C8, in the criterion's own words, taken from the prior art.

    "the words that call for a part, not the words that only sound alike —
    'page numbers' is not a list". KILLS: `if token in entry_covers_text`, the
    obvious implementation, under which "number" is inside "numbered" and the
    agent is sent to a list component to paginate something. A false
    'it already exists' is worse than a false 'build it': it costs the time to
    read the wrong block AND still ends in writing the right one.
    """
    _registered_kit(
        db_session,
        tmp_path / "lore-eden",
        modules={
            "src/index.ts": "export * from './list';\n",
            "src/list.tsx": (
                "/**\n * An ordered list.\n *\n * @covers numbered list\n */\n"
                "export function NumberedList() { return null; }\n"
            ),
        },
    )

    missed = _look_up(db_session, query="page numbers")
    hit = _look_up(db_session, query="numbered list")

    assert missed["entries"] == [], (
        "'page numbers' matched an entry covering 'numbered list' — the matcher is "
        "comparing substrings, so 'number' inside 'numbered' reads as a hit"
    )
    assert missed["basis"].emptiness is RetrievalEmptiness.NO_OVERLAP
    assert [entry.name for entry in hit["entries"]] == ["NumberedList"], (
        "the positive control failed, so the previous assertion proves nothing: a "
        "matcher that matches nothing at all also passes it"
    )


def test_a_whole_word_inside_a_multi_word_capability_still_matches(db_session, tmp_path):
    """C8's other edge: word-boundary matching must not become exact-string
    matching.

    KILLS: `query == covers`, which satisfies the `page numbers` assertion by
    matching nothing but anything. An agent asking for a "dialog" must find the
    entry covering "confirm dialog".
    """
    _registered_kit(db_session, tmp_path / "lore-eden")

    reply = _look_up(db_session, query="dialog")

    assert "ConfirmDialog" in {entry.name for entry in reply["entries"]}, (
        "'dialog' is a whole word of 'confirm dialog'; matching only on the exact "
        "capability string denies every partial ask an agent will actually make"
    )


def test_narrowing_is_case_insensitive_and_deterministic(db_session, tmp_path):
    """C8 — the same ask twice gives the same answer, and case is not a filter.

    A catalog whose answer depends on the caller's capitalisation is a catalog
    that denies a block for a reason nobody can see.
    """
    _registered_kit(db_session, tmp_path / "lore-eden")

    lower = [entry.name for entry in _look_up(db_session, query="confirm dialog")["entries"]]
    upper = [entry.name for entry in _look_up(db_session, query="Confirm Dialog")["entries"]]
    again = [entry.name for entry in _look_up(db_session, query="confirm dialog")["entries"]]

    assert lower == upper, f"case changed the answer: {lower} vs {upper}"
    assert lower == again, f"the same query gave two answers: {lower} vs {again}"
    assert lower, "the positive control is empty, so neither comparison proves anything"


def test_the_generator_and_the_query_read_the_same_entry_type(db_session, tmp_path):
    """One parser, one entry type: the query returns the generator's own entries.

    KILLS: a lookup that re-reads the tree its own way, or flattens entries into
    dicts and drops `usage` or `prerequisites` on the way — the two fields the
    rest of the criteria are about.
    """
    _registered_kit(db_session, tmp_path / "lore-eden")
    entry_type = symbol(catalog_module(), "BlockEntry", "R1")

    reply = _look_up(db_session, query="confirm dialog")

    assert all(isinstance(entry, entry_type) for entry in reply["entries"])
    [dialog] = [e for e in reply["entries"] if e.name == "ConfirmDialog"]
    assert dialog.usage and dialog.covers, "the query dropped the fields C4 and C5 asked for"


# ---- lg-carry-product-3361 AC1, AC2: a could-not-look reply is never silent -----------
#
# 897 built the distinction (C7 above) and left it unobservable: two of the three
# could-not-look arms logged nothing, so on any machine without the `lore-eden`
# row a component check that examined ZERO blocks left no warning anywhere.
# AC1 is the invariant over the arms, not one criterion per arm, and the first
# test below enumerates them FROM THE MODULE so a fourth arm added later fails
# it without anybody listing it.


def _lookup_logger_records(caplog):
    """Every record the lookup module's own logger emitted, any level.

    Collected at every level rather than at WARNING so "it logged, but at
    `debug`" is a visible failure instead of an absence — `debug` and `info` sit
    below the default handler level and are the same silence (CLAUDE.md, *No
    silent failures*).
    """
    return [record for record in caplog.records if record.name == lookup_module().__name__]


def test_every_could_not_look_return_routes_through_the_one_helper_that_logs():
    """AC1, enumerated FROM THE MODULE rather than from this ticket.

    The three live arms are driven below, one test each. This one is the part
    those three cannot assert: that a FOURTH arm, written next year by somebody
    who never read this file, cannot be silent by construction. Every `return`
    in `look_up_blocks` either goes through `_could_not_look` — the single helper
    AC1 puts the warning inside — or carries a literally empty `reason`, which is
    the honest "nothing failed" and is not a could-not-look reply at all.

    This test pins the ROUTING; the next one pins that routing means logging.
    Together they are what the three live-arm tests cannot say: a fix that
    instead adds `logger.warning` beside each of the two silent arms passes all
    three of those, and leaves the fourth arm silent again — it fails the next
    test, which calls the helper and nothing else.
    """
    import ast
    import inspect

    module = lookup_module()
    function = next(
        node
        for node in ast.walk(ast.parse(inspect.getsource(module)))
        if isinstance(node, ast.FunctionDef) and node.name == "look_up_blocks"
    )

    unrouted = []
    for statement in ast.walk(function):
        if not isinstance(statement, ast.Return):
            continue
        value = statement.value
        routed = (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "_could_not_look"
        )
        if routed:
            continue
        reasons = [
            item
            for key, item in zip(
                getattr(value, "keys", []), getattr(value, "values", []), strict=True
            )
            if isinstance(key, ast.Constant) and key.value == "reason"
        ]
        empty = len(reasons) == 1 and getattr(reasons[0], "value", "unset") == ""
        if not empty:
            unrouted.append(ast.unparse(value)[:80])

    assert unrouted == [], (
        "a return in `look_up_blocks` carries a reason without going through "
        f"`_could_not_look`, so its failure is logged nowhere: {unrouted}"
    )


def test_the_helper_every_arm_returns_through_logs_the_reason_it_was_given(caplog):
    """AC1's other half, asserted on the helper itself and behaviourally.

    The structural test above proves every arm routes here; this proves routing
    here means being logged. Called directly with a reason no arm produces, so
    it cannot pass on a warning emitted somewhere else.

    KILLS: a `_could_not_look` that builds the reply and logs nothing, which the
    structural test alone accepts.
    """
    module = lookup_module()
    helper = symbol(module, "_could_not_look", "lg-carry-product-3361 AC1")
    reason = "a reason no arm of this module writes, planted by this test"

    with caplog.at_level(1, logger=module.__name__):
        helper(RetrievalEmptiness.UNRESOLVED_SCOPE, MemoryStoreState.UNCONFIGURED, reason)

    records = _lookup_logger_records(caplog)
    assert len(records) == 1, f"one could-not-look reply produced {len(records)} records"
    assert records[0].levelno >= 30, (
        f"logged at {records[0].levelname}, which is below the default handler level and "
        "is the same silence the ticket is about"
    )
    assert reason in records[0].getMessage(), (
        f"the written reason is not in the logged message: {records[0].getMessage()!r}"
    )


def _drive_arm(session, arm: str, tmp_path, monkeypatch):
    """Put the library into one of the three could-not-look states, live."""
    if arm == "absent_row":
        return
    if arm == "repo_path_not_a_directory":
        not_a_directory = tmp_path / "lore-eden-is-a-file"
        not_a_directory.write_text("", encoding="utf-8")
        _library_workspace(session, not_a_directory)
        return
    _registered_kit(session, tmp_path / "lore-eden")

    def exploding(_root):
        raise PermissionError("the kit directory is not readable")

    monkeypatch.setattr(lookup_module(), "build_catalog", exploding)


@pytest.mark.parametrize(
    "arm",
    ["absent_row", "repo_path_not_a_directory", "build_catalog_failed"],
    ids=["absent-lore-eden-row", "repo-path-is-a-file", "build-catalog-raised"],
)
def test_each_live_arm_logs_its_reason_verbatim_exactly_once(
    db_session, tmp_path, monkeypatch, caplog, arm
):
    """AC1 and AC2 at all three arms, driven for real and not through the helper.

    AC2 is COUNTED rather than asserted present: the `build_catalog` arm already
    logged before this ticket, so a fix that adds the helper's warning and
    leaves the arm-local one in place emits two lines for one failure — a new
    lie about how often it happened in place of the old silence.

    The message must carry `reply["reason"]` VERBATIM, so a reworded or
    truncated log line fails: the reason is what names which of the three fixes
    the operator owes, and that is the whole distinction 897 built.
    """
    _drive_arm(db_session, arm, tmp_path, monkeypatch)

    with caplog.at_level(1, logger=lookup_module().__name__):
        reply = _look_up(db_session, query="confirm dialog")

    assert reply["reason"], f"{arm} produced no reason, so there is nothing to log"
    records = _lookup_logger_records(caplog)
    assert len(records) == 1, (
        f"{arm} produced {len(records)} log records for ONE could-not-look reply: "
        f"{[record.getMessage() for record in records]}"
    )
    assert records[0].levelno >= 30, f"{arm} logged at {records[0].levelname}"
    assert reply["reason"] in records[0].getMessage(), (
        f"{arm} logged {records[0].getMessage()!r}, which does not carry the written "
        f"reason {reply['reason']!r} verbatim"
    )


def test_a_read_that_matched_nothing_logs_no_warning_at_all(readable_library, caplog):
    """AC1's boundary, and the mutation the three arm tests invite.

    KILLS: `logger.warning(reason)` moved to the top of `look_up_blocks`, or a
    helper that logs unconditionally. A library that WAS read and happens to
    cover none of this ground is the honest empty — warning about it teaches an
    operator to ignore the warning that means the check did not run.
    """
    with caplog.at_level(1, logger=lookup_module().__name__):
        reply = _look_up(readable_library, query="undo redo log")

    assert reply["reason"] == ""
    assert _lookup_logger_records(caplog) == [], (
        "a successful read logged a failure: "
        f"{[record.getMessage() for record in _lookup_logger_records(caplog)]}"
    )
