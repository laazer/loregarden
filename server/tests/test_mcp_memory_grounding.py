"""The write-time refusal (S3) and the search reply's verdict (S2).

Ticket lg-code-knowledge-368, requirements R5 and R4/S2, acceptance criteria 5,
10 and 11. A claim stored ungrounded when its author asked for grounding is
precisely the silent failure this ticket exists to remove, so the refusal is
pinned on its MESSAGE and on the whole-write rejection, not merely on the raise.

Until lg-code-knowledge-284 builds a map in production every grounded write
meets the second of these three refusals. That inert state is a decision (R6),
so `test_a_checkout_with_no_map_refuses_with_its_own_message` pins the wording
that keeps "there is no map yet" from reading as the writing agent's mistake.

Repositories are built in fixtures. `tests/symbol_map_repos.py` owns the tree
shapes; the workspace, run and worktree wiring is below.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    GroundingVerdict,
    WorkItemType,
    Worktree,
    WorktreeState,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.symbol_map import build_symbol_map
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.grounding import (
    SymbolMapUnavailableError,
    UnfingerprintableSymbolError,
    UnknownSymbolAnchorError,
)
from sqlmodel import Session
from tests.factories import make_agent_run, make_ticket, make_workspace
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    FOREIGN_ANCHOR_NAME,
    TS_ANCHOR_NAME,
    commit_unindexed_change,
    foreign_grounding_repo_fixture,
    grounding_repo_fixture,
)

WS = "kb"
UNGROUNDED_FALLBACK = "write it without anchors to record it ungrounded"


@pytest.fixture(name="vault_dir")
def vault_dir_fixture(tmp_path, monkeypatch) -> Path:
    """A vault and a graph of this test's own, so nothing reaches iCloud."""
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr("loregarden.config.settings.obsidian_vault_dir", str(vault))
    monkeypatch.setattr(
        "loregarden.config.settings.memory_sqlite_url",
        f"sqlite:///{tmp_path / 'memory.db'}",
    )
    return vault


@pytest.fixture(name="world")
def world_fixture(isolated_db, vault_dir, grounding_repo):
    """A workspace rooted at the fixture repo, with a ticket and a run on it.

    The run is what `execute_memory_tool` resolves an anchor's checkout from
    (D8): `AgentRun` -> `ticket_id`/`workspace_id` -> `resolve_ticket_root`.
    """
    with Session(isolated_db) as session:
        workspace = make_workspace(session, slug=WS, repo_path=str(grounding_repo))
        ticket = make_ticket(session, workspace_id=workspace.id, external_id="kb-1")
        run = make_agent_run(session, workspace_id=workspace.id, ticket_id=ticket.id, run_code="R1")
        yield session, workspace, ticket, run


@pytest.fixture(name="mapped_world")
def mapped_world_fixture(world, grounding_repo):
    """The same world, with this checkout's map already built."""
    session, workspace, ticket, run = world
    build_symbol_map(session, workspace.id, grounding_repo)
    return session, workspace, ticket, run


def _memory_args(**extra):
    return {"title": "A grounded claim", "body": "It says so.", "workspace_slug": WS, **extra}


def _learning_args(**extra):
    return {"ticket_id": "kb-1", "workspace_slug": WS, "content": "A grounded learning.", **extra}


def _search(session, run_id: str = "") -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_search_memory",
            {"query": "grounded", "workspace_slug": WS},
            run_id=run_id,
        )
    )


def _nodes(tmp_path) -> list[sqlite3.Row]:
    """Every row in this workspace's graph, read without opening a store.

    Constructing a `MemoryGraphStore` CREATES the file, so a refused write
    checked through the service would be indistinguishable from one that wrote
    and was rolled back. A missing file is zero rows and nothing else.
    """
    database = tmp_path / WS / "memory.db"
    if not database.is_file():
        return []
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute("SELECT * FROM memory_nodes"))
    finally:
        conn.close()


# ==========================================================================
# R5 / criterion 5 and 11 — three refusals, three messages, never collapsed
# ==========================================================================


@pytest.mark.parametrize("tool", ["loregarden_upsert_memory", "loregarden_append_learning"])
def test_an_unknown_symbol_refuses_and_offers_the_names_that_do_exist(mapped_world, tool, tmp_path):
    """(a) UnknownSymbolAnchorError. It answers both halves of the reader's
    question — why it was not recorded, and what to write instead: the anchor
    as GIVEN, the workspace and sha it was looked up in, up to three nearest
    qualified names, and the ungrounded fallback."""
    session, _workspace, _ticket, run = mapped_world
    args = _memory_args if tool == "loregarden_upsert_memory" else _learning_args

    with pytest.raises(UnknownSymbolAnchorError) as raised:
        execute_tool(session, tool, args(anchors="pkg.alpha.stedy"), run_id=run.id)

    message = str(raised.value)
    assert "pkg.alpha.stedy" in message, "quotes the anchor as given"
    assert "pkg.alpha.steady" in message, "names a candidate that does exist"
    assert message.count("pkg.alpha.") <= 4, "the anchor plus at most three candidates"
    assert message.rstrip().endswith(UNGROUNDED_FALLBACK)
    assert _nodes(tmp_path) == []


def test_a_checkout_with_no_map_refuses_with_its_own_message(world, tmp_path):
    """(b) SymbolMapUnavailableError, and the pin on R6's inert state.

    Nothing builds the map in production until lg-code-knowledge-284, so this
    is the refusal every grounded write currently meets. It must be worded as
    the environment's state and must NOT be the unknown-symbol message, which
    would tell an agent its correct anchor does not exist.
    """
    session, _workspace, _ticket, run = world

    with pytest.raises(SymbolMapUnavailableError) as raised:
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(anchors="pkg.alpha.steady"),
            run_id=run.id,
        )

    message = str(raised.value)
    assert "lg-code-knowledge-284" in message
    assert "no symbol map" in message.lower()
    assert message.rstrip().endswith(UNGROUNDED_FALLBACK)
    assert _nodes(tmp_path) == []


def test_a_tier_with_no_fingerprint_refuses_with_its_own_message(mapped_world, tmp_path):
    """(c) UnfingerprintableSymbolError. D5 refuses a TypeScript anchor rather
    than hashing a guessed span; the amendment to criterion 11 is that this is
    a THIRD type, because folding it into (a) would tell an agent that a symbol
    the map plainly contains does not exist."""
    session, _workspace, _ticket, run = mapped_world

    with pytest.raises(UnfingerprintableSymbolError) as raised:
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(anchors=TS_ANCHOR_NAME),
            run_id=run.id,
        )

    message = str(raised.value)
    assert "lg-code-knowledge-386" in message
    assert message.rstrip().endswith(UNGROUNDED_FALLBACK)
    assert _nodes(tmp_path) == []


def test_the_three_error_types_are_distinct_and_so_are_their_messages(mapped_world):
    """Criterion 11's substance: three distinct causes, never collapsed into
    one message. Caught separately above; compared here, because 'distinct
    types' is cheap to satisfy with one shared message."""
    session, _workspace, _ticket, run = mapped_world
    types = (UnknownSymbolAnchorError, SymbolMapUnavailableError, UnfingerprintableSymbolError)

    assert len({*types}) == 3
    for one in types:
        for other in types:
            if one is not other:
                assert not issubclass(one, other), f"{one.__name__} is a kind of {other.__name__}"

    messages = set()
    for anchor, expected in (
        ("pkg.alpha.stedy", UnknownSymbolAnchorError),
        (TS_ANCHOR_NAME, UnfingerprintableSymbolError),
    ):
        with pytest.raises(expected) as raised:
            execute_tool(
                session, "loregarden_upsert_memory", _memory_args(anchors=anchor), run_id=run.id
            )
        messages.add(str(raised.value))
    assert len(messages) == 2


def test_every_refusal_is_worded_as_the_environment_not_the_agents_mistake(mapped_world, world):
    """UX S3. An agent told it got something wrong when the map simply has not
    been built yet learns to stop anchoring, which is the capability turned
    off by its own error copy."""
    session, _workspace, _ticket, run = mapped_world
    blaming = ("invalid", "illegal", "you must", "your mistake", "bad anchor")

    with pytest.raises(UnknownSymbolAnchorError) as raised:
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(anchors="pkg.alpha.stedy"),
            run_id=run.id,
        )

    lowered = str(raised.value).lower()
    assert not any(word in lowered for word in blaming), lowered


def test_a_refusal_rejects_the_whole_write_including_the_unanchored_half(mapped_world, tmp_path):
    """Criterion 5: no partial record, and no anchor-stripped downgrade. One
    anchor that resolves does not buy the write past one that does not."""
    session, _workspace, _ticket, run = mapped_world

    with pytest.raises(UnknownSymbolAnchorError):
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(anchors="pkg.alpha.steady, pkg.alpha.stedy"),
            run_id=run.id,
        )

    assert _nodes(tmp_path) == []


# ==========================================================================
# R5 — the happy path, and the write that asks for nothing
# ==========================================================================


@pytest.mark.parametrize(
    ("sent", "count"),
    [
        ("pkg.alpha.steady,pkg.alpha.edited", 2),
        ('["pkg.alpha.steady", "pkg.alpha.edited"]', 2),
        (["pkg.alpha.steady"], 1),
    ],
    ids=["comma", "json", "list"],
)
def test_anchors_arrive_in_the_shapes_tags_and_aliases_already_do(
    mapped_world, sent, count, tmp_path
):
    """R5's normalization. A JSON-looking string split on commas is how
    `'["routing", "rework"]'` once became two broken tags on the live graph."""
    session, _workspace, _ticket, run = mapped_world

    result = json.loads(
        execute_tool(session, "loregarden_upsert_memory", _memory_args(anchors=sent), run_id=run.id)
    )

    assert len(result["graph"]["anchors"]) == count


def test_the_normalizer_does_not_drop_the_anchors_argument():
    """A field the schema advertises and the normalizer drops is a silent
    no-op: the tool accepts the anchors and records the claim ungrounded."""
    for tool, base in (
        ("loregarden_upsert_memory", {"title": "T", "workspace_slug": WS}),
        (
            "loregarden_append_learning",
            {"ticket_id": "t", "workspace_slug": WS, "content": "B"},
        ),
    ):
        payload = normalize_tool_arguments(tool, {**base, "anchors": "a.b, c.d"})
        assert payload["anchors"] == ["a.b", "c.d"], tool


@pytest.mark.parametrize("anchors", [None, "", []], ids=["absent", "empty-string", "empty-list"])
def test_a_write_that_asks_for_no_anchors_resolves_nothing_and_stores_null(
    world, anchors, tmp_path
):
    """R5's last sentence. Grounding is optional per claim, so an ordinary
    write must not start refusing — and this world has no map at all, which is
    the state every production write is in until 284 lands."""
    session, _workspace, _ticket, run = world
    args = _memory_args() if anchors is None else _memory_args(anchors=anchors)

    execute_tool(session, "loregarden_upsert_memory", args, run_id=run.id)

    [row] = _nodes(tmp_path)
    assert row["anchors_json"] is None


def test_anchors_resolve_against_the_runs_own_worktree(world, grounding_repo, tmp_path):
    """Criterion 5's last sentence, and plan-risk's rank-2 assumption corrected.

    The map is built ONLY in the linked worktree, whose `pkg/alpha.py` carries
    a symbol the primary checkout does not have. A write resolving against the
    primary would raise SymbolMapUnavailableError; one resolving against the
    run's own tree stamps that tree's identity.
    """
    session, workspace, ticket, run = world
    linked = tmp_path / "linked"
    run_git(["worktree", "add", "-q", "-b", "side", str(linked)], cwd=grounding_repo, check=True)
    (linked / "pkg" / "alpha.py").write_text(
        "def only_in_the_worktree(ticket):\n    return ticket.id\n", encoding="utf-8"
    )
    run_git(["add", "-A"], cwd=linked, check=True)
    run_git(["commit", "-q", "-m", "worktree-only symbol"], cwd=linked, check=True)
    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(linked),
            state=WorktreeState.ACTIVE,
        )
    )
    session.commit()
    build_symbol_map(session, workspace.id, linked)

    execute_tool(
        session,
        "loregarden_upsert_memory",
        _memory_args(anchors="pkg.alpha.only_in_the_worktree"),
        run_id=run.id,
    )

    [hit] = _search(session, run.id)["graph"]
    [anchor] = hit["anchors"]
    assert anchor["checkout_identity"] == identify(linked)
    assert anchor["checkout_identity"] != identify(grounding_repo)


# ==========================================================================
# R4 / S2 / criterion 10 — loregarden_search_memory
# ==========================================================================


def test_an_unanchored_nodes_json_is_byte_identical_to_today(mapped_world):
    """S2's compatibility pin: a node that carries no anchors gains NOTHING, so
    no existing reader of this reply is touched."""
    session, _workspace, _ticket, run = mapped_world
    execute_tool(session, "loregarden_upsert_memory", _memory_args(), run_id=run.id)

    with_run = _search(session, run.id)
    without_run = _search(session)

    [hit] = with_run["graph"]
    assert "grounding" not in hit
    assert "anchors" not in hit
    assert with_run == without_run


def test_an_anchored_hit_carries_the_verdict_and_names_the_symbol_to_open(
    mapped_world, grounding_repo
):
    """S2's question and action: the reply names the symbol, and for a moved one
    the file and line to open in this checkout."""
    session, workspace, _ticket, run = mapped_world
    execute_tool(
        session,
        "loregarden_upsert_memory",
        _memory_args(anchors="pkg.alpha.steady"),
        run_id=run.id,
    )

    [hit] = _search(session, run.id)["graph"]

    grounding = hit["grounding"]
    assert grounding["verdict"] == GroundingVerdict.GROUNDED.value
    assert [a["qualified_name"] for a in grounding["anchors"]] == ["pkg.alpha.steady"]
    assert grounding["anchors"][0]["status"] == GroundingVerdict.GROUNDED.value
    assert grounding["anchors"][0]["location"] == "pkg/alpha.py:1"


def test_a_call_with_no_run_is_unverifiable_and_says_why(mapped_world):
    """S2: a verdict of UNVERIFIABLE with no reason is a defect, not a terse
    reply. With no run there is no checkout to verify against, and saying
    MISSING would invent a fact out of a missing argument."""
    session, _workspace, _ticket, run = mapped_world
    execute_tool(
        session,
        "loregarden_upsert_memory",
        _memory_args(anchors="pkg.alpha.steady"),
        run_id=run.id,
    )

    [hit] = _search(session)["graph"]

    assert hit["grounding"]["verdict"] == GroundingVerdict.UNVERIFIABLE.value
    assert (
        hit["grounding"]["reason"]
        == "this call carries no run, so there is no checkout to verify against"
    )


def test_the_search_limit_is_still_twenty():
    """S2's volume answer: at most 20 verdicts in one reply, unchanged. A
    grounding annotation is not a reason to widen the page."""
    assert (
        normalize_tool_arguments("loregarden_search_memory", {"query": "x", "workspace_slug": WS})[
            "limit"
        ]
        == 20
    )


# ==========================================================================
# The write-time argument, under shapes a bridge actually sends (test-break)
# ==========================================================================


def test_the_anchors_argument_drops_blanks_and_keeps_the_authors_order(mapped_world, tmp_path):
    """`tags` and `aliases` already strip and drop empties, and the anchors land
    in note frontmatter as an ordered list a person reads. A trailing comma from
    a model's string formatting must not become an anchor named ''— which would
    refuse the whole write with a message quoting nothing."""
    session, _workspace, _ticket, run = mapped_world

    result = json.loads(
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(anchors=" pkg.alpha.edited , , pkg.alpha.steady "),
            run_id=run.id,
        )
    )

    assert [a["qualified_name"] for a in result["graph"]["anchors"]] == [
        "pkg.alpha.edited",
        "pkg.alpha.steady",
    ]


@pytest.mark.parametrize(
    "anchors",
    ['{"qualified_name": "pkg.alpha.steady"}', [{"qualified_name": "pkg.alpha.steady"}], [7]],
    ids=["json-object", "list-of-dicts", "list-of-ints"],
)
def test_a_structurally_invalid_anchors_argument_rejects_the_whole_write(
    mapped_world, anchors, tmp_path
):
    """Criterion 5's core, at the argument rather than the symbol. An agent that
    sends the anchor RECORD instead of the name has asked for grounding and must
    not get an ungrounded row — a claim stored ungrounded when its author asked
    for grounding is the silent failure this ticket exists to remove. Which
    error type is the implementer's call; the silence is not.
    """
    session, _workspace, _ticket, run = mapped_world

    with pytest.raises(Exception):  # noqa: B017 - the type is open; the stored row is not
        execute_tool(
            session, "loregarden_upsert_memory", _memory_args(anchors=anchors), run_id=run.id
        )

    assert _nodes(tmp_path) == []


def test_the_same_anchor_twice_is_not_two_anchors(mapped_world, tmp_path):
    """A model repeating itself in a comma list is not an error worth refusing a
    learning over, but two identical records in the column mean the reader sees
    the same symbol named twice on one line."""
    session, _workspace, _ticket, run = mapped_world

    result = json.loads(
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(anchors="pkg.alpha.steady,pkg.alpha.steady"),
            run_id=run.id,
        )
    )

    assert [a["qualified_name"] for a in result["graph"]["anchors"]] == ["pkg.alpha.steady"]


def test_a_learning_stores_its_anchors_too(mapped_world, tmp_path):
    """R5 names both tools, and the parametrized refusal above proves only that
    both REFUSE. 597 of the 614 live nodes are learnings, so the tool that
    writes them is the one this capability mostly runs through."""
    session, _workspace, _ticket, run = mapped_world

    result = json.loads(
        execute_tool(
            session,
            "loregarden_append_learning",
            _learning_args(anchors="pkg.alpha.steady"),
            run_id=run.id,
        )
    )

    [anchor] = result["graph"]["anchors"]
    assert set(anchor) == {
        "qualified_name",
        "fingerprint",
        "path",
        "checkout_identity",
        "extractor_tier",
    }
    assert anchor["fingerprint"].startswith("sym1:")


# ==========================================================================
# S2 — the reply's UNVERIFIABLE reason, over a second cause
# ==========================================================================


def test_a_stale_map_annotates_the_hit_as_unverifiable_and_names_both_shas(
    mapped_world, grounding_repo
):
    """Criterion 10 says UNVERIFIABLE ALWAYS names which of five causes it was,
    and the designed suite pins one of them (no run on the call). This pins the
    cause an agent actually meets mid-run: it committed something, and the map
    now describes the tree it was standing on a minute ago. A bare
    "unverifiable" here is the terse reply the criterion calls a defect.
    """
    session, _workspace, _ticket, run = mapped_world
    execute_tool(
        session,
        "loregarden_upsert_memory",
        _memory_args(anchors="pkg.alpha.steady"),
        run_id=run.id,
    )
    commit_unindexed_change(grounding_repo)

    [hit] = _search(session, run.id)["graph"]

    assert hit["grounding"]["verdict"] == GroundingVerdict.UNVERIFIABLE.value
    assert hit["grounding"]["reason"], "UNVERIFIABLE with no reason is a defect, not a terse reply"
    assert hit["grounding"]["anchors"][0]["qualified_name"] == "pkg.alpha.steady"


def test_a_full_page_of_anchored_hits_each_carries_its_own_verdict(mapped_world):
    """S2's volume answer, measured rather than asserted in prose: the reply is
    capped at 20, and a page where only the first hit is annotated is how a
    per-page lookup that keyed on the wrong id would look from one test."""
    session, _workspace, _ticket, run = mapped_world
    for index in range(22):
        execute_tool(
            session,
            "loregarden_upsert_memory",
            _memory_args(title=f"A grounded claim {index}", anchors="pkg.alpha.steady"),
            run_id=run.id,
        )

    hits = _search(session, run.id)["graph"]

    assert 0 < len(hits) <= 20
    for hit in hits:
        assert hit["grounding"]["verdict"] == GroundingVerdict.GROUNDED.value
        assert hit["grounding"]["anchors"][0]["location"] == "pkg/alpha.py:1"


# ==========================================================================
# AC12 (lg-carry-product-829) — a foreign claim is never graded against THIS
# checkout
# ==========================================================================
#
# `claim_verdicts` resolves every anchor against one checkout's partition and
# is correct: it knows nothing about scope, and it is not where this is fixed.
# The partition goes where the hits are — `_annotate_search` — because that is
# the only place that knows which workspace a hit came out of.
#
# Skipping it does not produce an absent verdict. It produces `MISSING`, the
# worst-severity verdict in `symbol_map_enums`, which asserts that the code a
# claim describes was DELETED. The truth is that the code is in another
# repository. So each test below names `missing` as the wrong answer rather
# than merely asserting `unverifiable`: a partition that graded foreign hits
# and happened to return UNVERIFIABLE for an unrelated reason would otherwise
# pass.


FOREIGN_WS = "kb-other"

#: Quoted rather than imported, so a change to the production string fails in
#: this suite instead of silently making the assertions that exclude it vacuous.
_NO_RUN_REASON_TEXT = "this call carries no run, so there is no checkout to verify against"


@pytest.fixture(name="two_workspace_world")
def two_workspace_world_fixture(mapped_world, foreign_grounding_repo):
    """The mapped world, plus a second workspace in the same initiative.

    The foreign workspace gets a REAL checkout with a REAL symbol map, and its
    one anchorable symbol (`pkg.omega.elsewhere`) exists in no other fixture
    tree. That asymmetry is the whole point: an anchor both checkouts share
    grades GROUNDED against either of them and proves nothing.
    """
    session, workspace, ticket, run = mapped_world
    other = make_workspace(session, slug=FOREIGN_WS, repo_path=str(foreign_grounding_repo))
    build_symbol_map(session, other.id, foreign_grounding_repo)
    initiative = make_ticket(
        session,
        workspace_id=None,
        external_id="kb-init",
        title="Shared",
        work_item_type=WorkItemType.INITIATIVE,
    )
    ticket.parent_ticket_id = initiative.id
    session.add(ticket)
    other_ticket = make_ticket(
        session,
        workspace_id=other.id,
        external_id="kb-other-1",
        parent_ticket_id=initiative.id,
    )
    other_run = make_agent_run(
        session, workspace_id=other.id, ticket_id=other_ticket.id, run_code="R-other"
    )
    session.commit()
    return session, workspace, ticket, run, other, other_ticket, other_run


def _foreign_anchored_memory(session, other_run) -> None:
    """A learning WRITTEN BY the foreign workspace, through the real tool.

    Written by the real write path rather than planted: `claim_verdicts` reads
    `anchors_json` through `decode_anchors`, and a hand-built list is CORRUPT
    to it — which produces UNVERIFIABLE with no checks and an entirely
    different reason, so a planted row makes these tests pass for a reason
    that has nothing to do with the partition.
    """
    execute_tool(
        session,
        "loregarden_upsert_memory",
        {
            "title": "A grounded claim from elsewhere",
            "body": "It says so, over there.",
            "workspace_slug": FOREIGN_WS,
            "anchors": FOREIGN_ANCHOR_NAME,
        },
        run_id=other_run.id,
    )


def _scoped_search(session, run_id: str, ticket_id: str) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_search_memory",
            {"query": "grounded", "workspace_slug": WS, "ticket_id": ticket_id},
            run_id=run_id,
        )
    )


def test_a_foreign_anchored_hit_is_unverifiable_and_never_missing(two_workspace_world):
    """AC12, and Risk 1 — wrong, confident, and invisible.

    `MISSING` is the worst-severity verdict and asserts a deletion nobody
    observed, and `kb`'s map has no `pkg.omega.elsewhere`.

    The verdict assertion alone is NOT enough, which is why the reason is
    asserted beside it: a skipped partition can also land on UNVERIFIABLE by
    the no-entry route — a claim whose stored anchors `claim_verdicts` could
    not read gets UNVERIFIABLE with no checks and a corruption reason. Both
    wrong answers must be excluded here, not only the loud one.
    """
    session, _workspace, ticket, run, _other, _other_ticket, other_run = two_workspace_world
    _foreign_anchored_memory(session, other_run)

    [hit] = _scoped_search(session, run.id, ticket.external_id)["graph"]

    verdict = hit["grounding"]["verdict"]
    assert verdict != GroundingVerdict.MISSING.value, (
        "a claim about another repository is not a deletion in this one"
    )
    assert verdict == GroundingVerdict.UNVERIFIABLE.value
    assert hit["grounding"]["reason"] != _NO_RUN_REASON_TEXT
    assert hit["grounding"]["anchors"], "the claim was anchored, in another repository"


def test_the_reason_on_a_foreign_hit_names_the_workspace_the_claim_belongs_to(
    two_workspace_world,
):
    """AC12's reason clause. UNVERIFIABLE with no reason is a defect, and a
    reason that does not say WHICH workspace leaves the reader unable to go
    and look."""
    session, _workspace, ticket, run, _other, _other_ticket, other_run = two_workspace_world
    _foreign_anchored_memory(session, other_run)

    [hit] = _scoped_search(session, run.id, ticket.external_id)["graph"]

    reason = hit["grounding"]["reason"]
    assert reason, "UNVERIFIABLE with no reason is a defect, not a terse reply"
    assert FOREIGN_WS in reason, f"the reason must name the workspace: {reason!r}"


def test_a_foreign_hit_is_not_reported_as_the_no_entry_case(two_workspace_world):
    """AC12's other excluded answer. `claim_verdicts`' docstring makes the
    distinction load-bearing: no entry is reserved for a claim that was never
    anchored. This claim WAS anchored — in another repository — and the
    `anchors` list must still name what it was anchored to."""
    session, _workspace, ticket, run, _other, _other_ticket, other_run = two_workspace_world
    _foreign_anchored_memory(session, other_run)

    [hit] = _scoped_search(session, run.id, ticket.external_id)["graph"]

    assert hit["grounding"]["anchors"], "an anchored claim keeps its anchors"
    assert [a["qualified_name"] for a in hit["grounding"]["anchors"]] == [FOREIGN_ANCHOR_NAME]
    assert hit["grounding"]["reason"] != _NO_RUN_REASON_TEXT, (
        "this call carries a run; the no-run reason would be the wrong cause"
    )


def test_an_own_workspace_anchored_hit_is_graded_exactly_as_it_is_today(two_workspace_world):
    """AC12's companion, and the test that keeps the fix from being "grade
    nothing". The partition must change the foreign half only."""
    session, _workspace, ticket, run, _other, _other_ticket, other_run = two_workspace_world
    _foreign_anchored_memory(session, other_run)
    execute_tool(
        session,
        "loregarden_upsert_memory",
        _memory_args(anchors="pkg.alpha.steady"),
        run_id=run.id,
    )

    hits = {
        hit["workspace_slug"]: hit
        for hit in _scoped_search(session, run.id, ticket.external_id)["graph"]
    }

    mine = hits[WS]["grounding"]
    assert mine["verdict"] == GroundingVerdict.GROUNDED.value
    assert mine["anchors"][0]["location"] == "pkg/alpha.py:1"
    assert hits[FOREIGN_WS]["grounding"]["verdict"] == GroundingVerdict.UNVERIFIABLE.value


def test_an_unanchored_foreign_hit_gains_no_grounding_object_at_all(two_workspace_world):
    """The compatibility pin, carried across the partition: a node with no
    anchors is byte-identical to what it was. Annotating every foreign hit —
    anchored or not — would make the partition itself a reply change."""
    session, _workspace, ticket, run, _other, _other_ticket, _other_run = two_workspace_world
    memory = AgentMemoryService.from_settings()
    memory.require_graph(FOREIGN_WS).upsert_node(
        title="A grounded claim with no anchors",
        body="It says so.",
        workspace_slug=FOREIGN_WS,
        node_type="learning",
    )

    [hit] = _scoped_search(session, run.id, ticket.external_id)["graph"]

    assert hit["workspace_slug"] == FOREIGN_WS
    assert "grounding" not in hit


def test_the_partition_is_by_the_workspace_the_hit_came_from_not_by_the_scope(
    two_workspace_world,
):
    """BREAKER for AC12: "the scope is wider than one workspace, so grade
    nothing" passes every test above except this one. An agent that searches
    with initiative scope and gets back UNVERIFIABLE for its OWN anchored
    learnings has lost grounding entirely — the whole feature, silently.
    """
    session, _workspace, ticket, run, _other, _other_ticket, _other_run = two_workspace_world
    execute_tool(
        session,
        "loregarden_upsert_memory",
        _memory_args(anchors="pkg.alpha.steady"),
        run_id=run.id,
    )

    [hit] = _scoped_search(session, run.id, ticket.external_id)["graph"]

    assert hit["workspace_slug"] == WS
    assert hit["grounding"]["verdict"] == GroundingVerdict.GROUNDED.value


def test_a_hit_from_outside_the_runs_own_checkout_is_never_graded_missing(
    two_workspace_world,
):
    """AC12 on the call that names another workspace's slug.

    The partition keys on the REQUESTED slug, so a run standing in `kb` that
    passes `workspace_slug=kb-other` reports every `kb-other` hit as its own
    and grades it against `kb`'s partition — which is Risk 1 exactly: the
    verdict comes back `missing`, the worst-severity verdict, asserting that
    code nobody deleted was deleted, about a repository this checkout has
    never seen. `missing` is named here as the wrong answer rather than only
    asserting `unverifiable`, the same way the AC12 tests above do.

    The grading question is "is this claim's code in the tree in front of
    me", so the key is the workspace of the run's own checkout
    (`_run_checkout`), not the slug the caller asked about.
    """
    session, _workspace, ticket, run, _other, _other_ticket, other_run = two_workspace_world
    _foreign_anchored_memory(session, other_run)

    reply = json.loads(
        execute_tool(
            session,
            "loregarden_search_memory",
            {
                "query": "grounded",
                "workspace_slug": FOREIGN_WS,
                "ticket_id": ticket.external_id,
            },
            run_id=run.id,
        )
    )

    [hit] = reply["graph"]
    assert hit["workspace_slug"] == FOREIGN_WS
    grounding = hit["grounding"]
    assert grounding["verdict"] != GroundingVerdict.MISSING.value, (
        "a claim about another repository is not a deletion in this one, "
        "whichever slug the caller passed"
    )
    assert grounding["verdict"] == GroundingVerdict.UNVERIFIABLE.value
    assert grounding["reason"], "UNVERIFIABLE with no reason is a defect, not a terse reply"
    assert FOREIGN_WS in grounding["reason"], (
        f"the reason must name the workspace the claim belongs to: {grounding['reason']!r}"
    )
