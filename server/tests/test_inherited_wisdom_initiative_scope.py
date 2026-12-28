"""The PUSH path fans out over an initiative, labelled and never graded here.

lg-carry-product-3288, AC1-AC5 and AC8-AC9. The sibling of
`test_memory_search_initiative_scope.py`, which pins the same fan-out on the
PULL path (`loregarden_search_memory`). This file pins the path an agent
cannot opt into: the "Related learnings" block every stage prompt carries,
built by `build_inherited_wisdom` over `AgentMemoryService.recall_related`
and bound at `agents/executors/cli.py`.

Four of these fail while producing a briefing that is non-empty, correctly
shaped and plausible, which is why each is pinned at the layer named rather
than at whatever is easiest to assert:

* **AC2 is observed at `recall_related`'s RETURN order**, never at the
  rendered text. `rank_learnings` (inherited_wisdom.py) re-sorts afterwards on
  pooled confidence and may legitimately put a foreign row first, so a
  rendered-order test is red for a correct implementation.
* **AC3's label is the ONLY thing a reader sees** about a foreign row:
  `UNVERIFIABLE` is in `_SILENT`, so `_grounding_note` renders nothing, and it
  is in neither `_DEMOTING` nor the printed set, so nothing reorders either.
* **AC4 is about which claims reach the grader**, not only about the verdict:
  `claim_verdicts` is scope-blind and correct, and resolving a foreign anchor
  against this checkout answers `MISSING` — the worst verdict there is,
  asserting a deletion nobody observed.
* **AC5's failure is silent**: supersede edges live in the same graph file as
  their node, so one `superseded_by` call over merged ids labels foreign rows
  with nothing and reads exactly like "nothing supersedes them".

Nothing here asserts that a particular live initiative spans particular
workspaces. That is data; the scope is always passed explicitly or derived
from a database this suite builds itself.
"""

from __future__ import annotations

import ast
import inspect
from functools import partial
from pathlib import Path
from unittest.mock import patch

import loregarden
import pytest
from loregarden.agents import inherited_wisdom
from loregarden.agents.executors.prompt_briefing import inherited_context
from loregarden.agents.inherited_wisdom import build_inherited_wisdom
from loregarden.models.domain import (
    AgentRun,
    MemoryBriefingAssembly,
    MemoryRelationType,
    WorkItemType,
)
from loregarden.models.domain.symbol_map_enums import GroundingVerdict
from loregarden.services.memory_claim_scope import foreign_claim_reason
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import ObsidianMemoryStore
from loregarden.services.symbol_map.grounding import ClaimGrounding, GroundingCheck
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session
from tests.memory_helpers import briefing_ticket, frozen_clock

OWN = "alpha"
FOREIGN = "beta"
OUTSIDE = "gamma"
SCOPE = [OWN, FOREIGN]

#: The ticket's own words. `_recall_query` searches title + description, and
#: every seeded body below repeats them, so a row that fails to surface failed
#: to be READ rather than failing to match.
_TITLE = "The shardcast runner needs a lease before it boots"
_BODY = "The shardcast runner needs a lease before it boots."

_ticket = partial(briefing_ticket, title=_TITLE)


@pytest.fixture(name="graph_base")
def graph_base_fixture(tmp_path) -> Path:
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    return base


@pytest.fixture(name="memory")
def memory_fixture(graph_base) -> AgentMemoryService:
    """Graph only. The vault leg is single-workspace by `memory_authority` and
    is pinned separately by `vault_memory` below."""
    return AgentMemoryService(obsidian=None, graph_sqlite_base=graph_base)


@pytest.fixture(name="vault_memory")
def vault_memory_fixture(graph_base, tmp_path) -> AgentMemoryService:
    vault = tmp_path / "vault"
    vault.mkdir()
    return AgentMemoryService(obsidian=ObsidianMemoryStore(vault), graph_sqlite_base=graph_base)


def _graph_path(graph_base: Path, slug: str) -> Path:
    return graph_base.parent / slug / graph_base.name


def _learning(memory: AgentMemoryService, slug: str, title: str, *, body: str = _BODY, **kw) -> str:
    return memory.require_graph(slug).upsert_node(
        title=title, body=body, workspace_slug=slug, node_type="learning", **kw
    )["id"]


def _recall(memory: AgentMemoryService, scope: list[str] | None = None) -> list[dict]:
    return memory.recall_related(_TITLE, workspace_slugs=scope if scope is not None else SCOPE)


def _briefing(memory: AgentMemoryService, scope: list[str] | None = None, **kw):
    return build_inherited_wisdom(
        _ticket(), scope if scope is not None else SCOPE, memory=memory, **kw
    )


def _line_for(text: str, title: str) -> str:
    """The claim's OWN bullet, not a digest line that merely names it."""
    return next(line for line in text.splitlines() if line.startswith(f"- **{title}**"))


def _notes(line: str) -> str:
    """The `_( … )_` note suffix of one rendered learning line, without the wrapper."""
    assert line.endswith(")_"), f"line carries no note suffix: {line!r}"
    return line[line.rindex("_(") + 2 : -2]


def _claim(verdict, qualified_name, location="", reason="") -> ClaimGrounding:
    check = GroundingCheck(
        verdict=verdict, qualified_name=qualified_name, location=location, reason=reason
    )
    return ClaimGrounding(verdict=verdict, checks=(check,), reason=reason)


_ANCHOR = [{"qualified_name": "pkg.alpha.handler", "kind": "function"}]


# ==========================================================================
# AC1 — the scope is a list, and the graph leg reads every slug in it
# ==========================================================================


def test_a_learning_recorded_in_a_sibling_workspace_reaches_the_briefing(memory):
    """AC1, at the service layer. The criterion's own sentence."""
    _learning(memory, FOREIGN, "Lease lesson from beta")

    assert "Lease lesson from beta" in _briefing(memory).text


def test_a_workspace_outside_the_scope_is_not_recalled(memory):
    """AC1's negative half, and the whole reason the scope is derived rather
    than "every workspace on the box". Without this, "fan out" passes by
    reading every graph file under the base."""
    _learning(memory, FOREIGN, "Lease lesson from beta")
    _learning(memory, OUTSIDE, "Lease lesson from gamma")

    text = _briefing(memory).text

    assert "Lease lesson from beta" in text
    assert "Lease lesson from gamma" not in text


def test_a_single_slug_scope_answers_exactly_as_one_workspace_always_did(memory):
    """The control for every test above it. A fan-out that always widened —
    or one that silently read the base file — passes the positive cases."""
    _learning(memory, OWN, "Lease lesson from alpha")
    _learning(memory, FOREIGN, "Lease lesson from beta")

    text = _briefing(memory, [OWN]).text

    assert "Lease lesson from alpha" in text
    assert "Lease lesson from beta" not in text


def test_every_recalled_row_names_the_workspace_it_came_from(memory):
    """The enabling change (`_graph_candidates` drops `workspace_slug` today).
    AC2, AC3, AC4 and AC5 are all unverifiable without it, and a row with no
    provenance is a claim about another repository presented as one about
    this one."""
    own = _learning(memory, OWN, "Lease lesson from alpha")
    foreign = _learning(memory, FOREIGN, "Lease lesson from beta")

    by_id = {row["id"]: row["workspace_slug"] for row in _recall(memory)}

    assert by_id == {own: OWN, foreign: FOREIGN}


def test_a_duplicated_slug_in_the_scope_is_read_once(memory):
    """A slug listed twice would hand the reader two copies of one lesson to
    read as two corroborating lessons, and spend two of five briefing slots
    on it."""
    _learning(memory, FOREIGN, "Lease lesson from beta")

    rows = _recall(memory, [OWN, FOREIGN, FOREIGN])

    assert len(rows) == 1


def test_the_limit_applies_to_the_merged_set_and_not_to_each_slug(memory):
    """BREAKER for AC1. `_MAX_MEMORY_HITS` is 5 briefing slots for the WHOLE
    scope. Capping per slug and concatenating in slug order lets the order of
    the list decide which lessons an agent reads — the reader's own three weak
    rows crowd out the two that actually answer the ticket — and the telemetry
    still reports a full 5 either way, which is the measured loss this ticket
    opens with."""
    for index in range(3):
        _learning(memory, OWN, f"Lease {index}", body="A lease.")
    best = {_learning(memory, FOREIGN, f"Lease lesson from beta {index}") for index in range(2)}

    rows = memory.recall_related(_TITLE, workspace_slugs=SCOPE, limit=2)

    assert {row["id"] for row in rows} == best


def test_reversing_the_scope_does_not_change_which_rows_survive_the_limit(memory):
    """BREAKER for AC1, the other half: nothing in the briefing or its
    telemetry would show a cap that the slug order decided. Overlaps differ
    here, so the AC2 tiebreak — which legitimately depends on which slug is
    the caller's own — never fires."""
    strong = _learning(memory, FOREIGN, "Lease lesson from beta")
    weak = _learning(memory, OUTSIDE, "Lease", body="A lease.")

    forward = memory.recall_related(_TITLE, workspace_slugs=[FOREIGN, OUTSIDE], limit=1)
    reverse = memory.recall_related(_TITLE, workspace_slugs=[OUTSIDE, FOREIGN], limit=1)

    assert [row["id"] for row in forward] == [strong]
    assert [row["id"] for row in reverse] == [strong], f"the weaker row {weak} won on slug order"


def test_one_lesson_present_in_two_graphs_is_recalled_once_as_the_readers_own(memory):
    """Pre-cutover residue and a hand-copied lesson both put identical content
    in two graph files. `_content_key` already dedupes it; after the fan-out
    the surviving copy must be the reader's own, or a row the reader can open
    is replaced by one they cannot — and a row labelled `from workspace beta`
    about code that is in fact in their own tree is worse than no label."""
    with frozen_clock("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"):
        own = _learning(memory, OWN, "Lease lesson shared by both")
        _learning(memory, FOREIGN, "Lease lesson shared by both")

    rows = _recall(memory)

    assert [(row["id"], row["workspace_slug"]) for row in rows] == [(own, OWN)]


def test_a_slug_that_is_not_a_bare_path_segment_is_still_refused(memory):
    """The constraint's own words: no second slug validator at the fan-out.
    The one rule (`require_bare_segment`, reached inside
    `graph_path_for_workspace`) must run for EVERY slug rather than for the
    first, and refuse rather than rewrite — a rewritten slug silently points
    this workspace at a different graph file."""
    with pytest.raises(ValueError, match="bare path segment"):
        memory.recall_related(_TITLE, workspace_slugs=[OWN, "../escape"])


def test_an_empty_scope_is_refused_rather_than_read_as_every_tenant(memory):
    """An empty slug resolves to the shared multi-tenant BASE graph file, so a
    scope of nothing read as "no scope" is every tenant's rows at once. The
    pull path refuses it (`memory_agent_search.search_scope`); so does this."""
    with pytest.raises(ValueError, match="scope"):
        memory.recall_related(_TITLE, workspace_slugs=[])


def test_the_briefing_refuses_an_empty_scope_rather_than_degrading_to_one(memory):
    """`build_inherited_wisdom` never raises on a STORE failure — memory is
    optional infrastructure. An empty scope is not a store failure, it is a
    caller bug whose quiet degradation reads the shared base file, so it is
    refused at the boundary before any store is touched."""
    with pytest.raises(ValueError, match="scope"):
        build_inherited_wisdom(_ticket(), [], memory=memory)


def test_a_checkpoint_in_a_sibling_workspace_is_not_inherited(vault_memory):
    """R1 — the GRAPH leg only. `memory_authority` settles that the vault
    carries `blog_post | checkpoint`, which is not the durable shared
    knowledge AC1 names; widening it would also scan every sibling's notes off
    iCloud-synced storage on every prompt build."""
    ticket = _ticket()
    for slug, entry in ((OWN, "Alpha decided to lease first."), (FOREIGN, "Beta did not.")):
        vault_memory.append_checkpoint(
            ticket_id=ticket.external_id, workspace_slug=slug, run_id="run_1", entry=entry
        )

    text = _briefing(vault_memory).text

    assert "Alpha decided to lease first." in text
    assert "Beta did not." not in text


# ==========================================================================
# AC2 — own workspace wins a tie, and only a tie
#
# Observed at `recall_related`'s RETURN value. See the module docstring.
# ==========================================================================


def test_a_tie_on_overlap_returns_the_own_workspace_row_first(memory):
    """AC2. The foreign row is written SECOND, so it carries the later
    `updated_at` and `rank_by_overlap`'s existing recency tiebreak puts it
    first — which is what makes this test fail today rather than pass by
    accident."""
    with frozen_clock("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"):
        own = _learning(memory, OWN, "Lease lesson from alpha")
        foreign = _learning(memory, FOREIGN, "Lease lesson from beta")

    rows = _recall(memory)

    assert rows[0]["overlap"].value == rows[1]["overlap"].value, "the premise: a real tie"
    assert [row["id"] for row in rows] == [own, foreign]


def test_a_better_matching_foreign_row_still_outranks_a_weaker_own_row(memory):
    """BREAKER for AC2: a quota, or a sort keyed on workspace FIRST, passes
    the tie test above and silently buries the best lesson in the corpus.
    "A tiebreak, not a quota" is the criterion's own wording."""
    own = _learning(memory, OWN, "Lease", body="A lease.")
    foreign = _learning(memory, FOREIGN, "Lease lesson from beta")

    rows = _recall(memory)

    assert rows[0]["overlap"].value > rows[1]["overlap"].value, "the premise: not a tie"
    assert [row["id"] for row in rows] == [foreign, own]


def test_recency_order_inside_one_workspace_survives_the_re_sort(memory):
    """BREAKER for AC2: an UNSTABLE sort, or one whose key touches anything
    besides (overlap, own-first), destroys `rank_by_overlap`'s recency order
    within a workspace — and nothing in the briefing would show it."""
    with frozen_clock(
        "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00"
    ):
        oldest = _learning(memory, OWN, "Lease lesson one")
        middle = _learning(memory, OWN, "Lease lesson two")
        newest = _learning(memory, OWN, "Lease lesson three")

    rows = _recall(memory)

    assert [row["id"] for row in rows] == [newest, middle, oldest]


def test_the_own_workspace_tiebreak_does_not_disturb_superseded_last(memory):
    """AC2's last clause — `_superseded_last` remains stable AFTER the sort.

    All three rows tie on overlap. The own-first sort puts both alpha rows
    ahead of beta's; supersession then moves the retired alpha row behind it.
    A `_superseded_last` applied BEFORE the workspace tiebreak loses that.
    """
    with frozen_clock(
        "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00"
    ):
        retired = _learning(memory, OWN, "Lease lesson retired")
        current = _learning(memory, OWN, "Lease lesson current")
        foreign = _learning(memory, FOREIGN, "Lease lesson from beta")
    memory.create_relation(
        source_id=current,
        target_id=retired,
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=OWN,
    )

    rows = _recall(memory)

    assert [row["id"] for row in rows] == [current, foreign, retired]


# ==========================================================================
# AC3 / AC9-D1 — a foreign lesson says which workspace it belongs to
# ==========================================================================


def test_a_foreign_learning_is_labelled_with_its_workspace(memory):
    """AC3 / D1. Verbatim copy: `from workspace <slug>`. The slug is the only
    token that lets a reader act — it names the tree the files are in."""
    _learning(memory, FOREIGN, "Lease lesson from beta")

    line = _line_for(_briefing(memory).text, "Lease lesson from beta")

    assert "from workspace beta" in _notes(line)


def test_an_own_workspace_learning_carries_no_such_label(memory):
    """AC3's negative half. On a single-workspace run every line would
    otherwise carry the same six words, which trains the reader to skip the
    slot the label needs."""
    _learning(memory, OWN, "Lease lesson from alpha")

    line = _line_for(_briefing(memory).text, "Lease lesson from alpha")

    assert "from workspace" not in line
    assert not line.endswith(")_"), "no note suffix at all on a bare own-workspace row"


def test_the_label_renders_when_every_other_note_is_absent(memory):
    """D1's whole reason for being unconditional, and the single easiest way
    to ship this ticket looking done.

    Confidence is None (no lookup), nothing supersedes the row, and its
    grounding verdict would be UNVERIFIABLE, which `_SILENT` renders as
    nothing. A label appended to a `notes` list only when that list is
    non-empty therefore vanishes on exactly the common foreign row.
    """
    _learning(memory, FOREIGN, "Lease lesson from beta")

    line = _line_for(_briefing(memory).text, "Lease lesson from beta")

    assert _notes(line) == "from workspace beta"


def test_the_label_is_the_first_entry_of_the_note_suffix(memory):
    """D1's placement. It SCOPES everything after it: the title, the summary
    and the successor's title are all claims about another repository, and a
    reader who meets the scope after the claim has already read the claim as
    their own."""
    retired = _learning(memory, FOREIGN, "Lease lesson retired")
    current = _learning(memory, FOREIGN, "Lease lesson current")
    memory.create_relation(
        source_id=current,
        target_id=retired,
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=FOREIGN,
    )

    notes = _notes(_line_for(_briefing(memory).text, "Lease lesson retired"))

    assert notes.startswith("from workspace beta; ")
    assert "superseded by Lease lesson current" in notes


def test_the_label_names_each_rows_own_workspace_and_not_one_shared_slug(memory):
    """BREAKER: labelling every non-first row with `workspace_slugs[1]`, or
    with the scope, passes every two-workspace test above."""
    _learning(memory, FOREIGN, "Lease lesson from beta")
    _learning(memory, OUTSIDE, "Lease lesson from gamma")

    text = _briefing(memory, [OWN, FOREIGN, OUTSIDE]).text

    assert "from workspace beta" in _notes(_line_for(text, "Lease lesson from beta"))
    assert "from workspace gamma" in _notes(_line_for(text, "Lease lesson from gamma"))


# ==========================================================================
# AC4 — no foreign claim is graded against this checkout
# ==========================================================================


def test_a_foreign_anchored_claim_is_never_handed_to_this_checkouts_grader(memory):
    """AC4's partition, at the seam. `claim_verdicts` resolves every anchor
    against ONE checkout's partition and knows nothing about scope — which is
    correct, and is why the partition sits outside it."""
    own = _learning(memory, OWN, "Lease lesson from alpha", anchors=_ANCHOR)
    _learning(memory, FOREIGN, "Lease lesson from beta", anchors=_ANCHOR)
    seen: list[list[tuple[str, str]]] = []

    def record(claims):
        seen.append(list(claims))
        return {}

    _briefing(memory, grounding_lookup=record)

    assert len(seen) == 1
    assert [claim_id for claim_id, _anchors in seen[0]] == [own]


def test_a_foreign_anchored_claim_is_unverifiable_and_names_its_workspace(memory):
    """AC4's verdict, in the criterion's own words. `missing` is the WRONG
    answer here: it is the worst-severity verdict there is and asserts a
    deletion nobody observed, about code that simply lives in another tree.

    Called directly because the verdict is invisible in the rendered text —
    `UNVERIFIABLE` is in `_SILENT` — so a text-level assertion cannot tell
    this apart from the defect.
    """
    _learning(memory, OWN, "Lease lesson from alpha", anchors=_ANCHOR)
    foreign = _learning(memory, FOREIGN, "Lease lesson from beta", anchors=_ANCHOR)
    hits = _recall(memory)

    verdicts, unavailable = inherited_wisdom._groundings(lambda claims: {}, hits, _ticket(), OWN)

    assert unavailable is False
    assert foreign in verdicts, "not the no-entry case, which is reserved for an unanchored claim"
    claim = verdicts[foreign]
    assert claim.verdict is GroundingVerdict.UNVERIFIABLE
    assert claim.verdict is not GroundingVerdict.MISSING
    # AC9-D2: ONE spelling, shared with the pull path. A reason written here
    # instead would satisfy "names the workspace" and be the second copy.
    assert claim.reason == foreign_claim_reason(FOREIGN)
    assert OWN not in claim.reason, "it names the claim's workspace, not the reader's"


def test_an_unanchored_foreign_claim_still_gets_no_entry(memory):
    """AC4's other half, and the distinction the criterion draws explicitly.
    "No entry" is reserved for a claim that was never anchored; a blanket
    UNVERIFIABLE for every foreign row erases it."""
    unanchored = _learning(memory, FOREIGN, "Lease lesson from beta")
    hits = _recall(memory)

    verdicts, _unavailable = inherited_wisdom._groundings(lambda claims: {}, hits, _ticket(), OWN)

    assert unanchored not in verdicts


def test_an_own_workspace_anchored_claim_is_graded_exactly_as_it_is_today(memory):
    """AC4's last clause. A partition that simply stopped grading — or that
    keyed on the SCOPE rather than on the checkout — loses grounding on the
    reader's own learnings, silently."""
    own = _learning(memory, OWN, "Lease lesson from alpha", anchors=_ANCHOR)
    graded = {own: _claim(GroundingVerdict.CHANGED, "pkg.alpha.handler")}

    verdicts, _unavailable = inherited_wisdom._groundings(
        lambda claims: graded, _recall(memory), _ticket(), OWN
    )

    assert verdicts[own].verdict is GroundingVerdict.CHANGED


def test_a_foreign_anchored_claim_is_neither_demoted_nor_labelled_with_a_verdict(memory):
    """AC4 as a reader sees it, and the behaviour change that is actually
    visible. A grader handed a foreign anchor answers MISSING, which both
    prints a wrong verdict word and sorts the row last — so the fix removes a
    wrong demotion as well as a wrong verdict.

    The fake grades everything it is GIVEN as MISSING, which is what a real
    `claim_verdicts` does with an anchor naming a symbol this tree never had.
    """
    _learning(memory, OWN, "Lease lesson from alpha", anchors=_ANCHOR)
    _learning(memory, FOREIGN, "Lease lesson from beta", anchors=_ANCHOR)

    text = _briefing(
        memory,
        grounding_lookup=lambda claims: {
            claim_id: _claim(GroundingVerdict.MISSING, "pkg.alpha.handler")
            for claim_id, _anchors in claims
        },
    ).text

    assert "MISSING" not in _line_for(text, "Lease lesson from beta")
    assert "MISSING pkg.alpha.handler" in _line_for(text, "Lease lesson from alpha"), (
        "the own-workspace row is graded exactly as it is today"
    )


# ==========================================================================
# AC5 — supersede labelling and the 1-hop digest run per slug
# ==========================================================================


def test_a_superseded_foreign_row_is_still_labelled_with_its_successor(memory):
    """AC5. `memory_relations` and the supersede edges live in the SAME file
    as the node, so one `superseded_by` call over merged ids finds no edge for
    a foreign row and labels it with nothing — which reads exactly like
    "nothing supersedes it"."""
    retired = _learning(memory, FOREIGN, "Lease lesson retired")
    current = _learning(memory, FOREIGN, "Lease lesson current")
    memory.create_relation(
        source_id=current,
        target_id=retired,
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=FOREIGN,
    )

    rows = {row["id"]: row["superseded_by"] for row in _recall(memory)}

    assert rows[retired] == [{"id": current, "title": "Lease lesson current"}]
    assert rows[current] == []


def test_supersession_is_read_in_each_rows_own_graph_and_not_across_them(memory):
    """BREAKER for AC5: a single call against the OWN graph over merged ids
    labels only own rows; a single call against the LAST slug's graph labels
    only that slug's. Both pass the single-workspace suite."""
    own_retired = _learning(memory, OWN, "Lease lesson alpha retired")
    own_current = _learning(memory, OWN, "Lease lesson alpha current")
    foreign_retired = _learning(memory, FOREIGN, "Lease lesson beta retired")
    foreign_current = _learning(memory, FOREIGN, "Lease lesson beta current")
    memory.create_relation(
        source_id=own_current,
        target_id=own_retired,
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=OWN,
    )
    memory.create_relation(
        source_id=foreign_current,
        target_id=foreign_retired,
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=FOREIGN,
    )

    labelled = {row["id"]: bool(row["superseded_by"]) for row in _recall(memory)}

    assert labelled == {
        own_retired: True,
        own_current: False,
        foreign_retired: True,
        foreign_current: False,
    }


def test_the_one_hop_digest_under_a_foreign_learning_reads_its_own_graph(memory):
    """AC5's `related_digest_rows` half. It keeps its single-slug signature —
    cross-workspace edges do not exist — so the CALLER loops it. A single call
    with merged ids against one graph renders no digest for foreign rows."""
    anchor = _learning(memory, FOREIGN, "Lease lesson from beta")
    other = _learning(memory, FOREIGN, "Leases belong to the scheduler", body="Not the runner.")
    memory.create_relation(
        source_id=other,
        target_id=anchor,
        relation_type=MemoryRelationType.CONTRADICTS,
        workspace_slug=FOREIGN,
    )

    assert "_contradicts_: Leases belong to the scheduler" in _briefing(memory).text


# ==========================================================================
# AC1 (binding) — cli.py derives the scope from the run's ticket
# ==========================================================================


@pytest.fixture(name="world")
def world_fixture(isolated_db, tmp_path):
    """Two workspaces, one initiative spanning them, and a ticket in each."""
    with Session(isolated_db, expire_on_commit=False) as session:
        alpha = make_workspace(session, slug=OWN)
        beta = make_workspace(session, slug=FOREIGN)
        initiative = make_ticket(
            session,
            workspace_id=None,
            external_id="init-shared",
            title="Shared",
            work_item_type=WorkItemType.INITIATIVE,
        )
        ticket = make_ticket(
            session,
            workspace_id=alpha.id,
            external_id="alpha-1",
            title=_TITLE,
            parent_ticket_id=initiative.id,
        )
        make_ticket(
            session,
            workspace_id=beta.id,
            external_id="beta-1",
            parent_ticket_id=initiative.id,
        )
        run = AgentRun(
            run_code="run_scope",
            ticket_id=ticket.id,
            workspace_id=alpha.id,
            agent_id="static_qa",
            skill_name="",
            stage_key="testing",
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        yield session, alpha, ticket, run


def _inherited(session, workspace, ticket, run, memory, repo_root: Path) -> str:
    with patch.object(AgentMemoryService, "from_settings", return_value=memory):
        return inherited_context(
            session,
            ticket,
            run,
            workspace,
            is_verify=False,
            assembly_source=MemoryBriefingAssembly.DISPATCH,
            repo_root=repo_root,
        )


def test_the_binding_derives_the_scope_from_the_runs_own_ticket(world, memory, tmp_path):
    """AC1 at the binding, which is the only production caller. The scope is
    never an argument an operator supplies: a stage agent reading its own
    prompt never calls a tool, which is the whole finding."""
    session, alpha, ticket, run = world
    _learning(memory, FOREIGN, "Lease lesson from beta")

    text = _inherited(session, alpha, ticket, run, memory, tmp_path)

    assert "Lease lesson from beta" in text
    assert "from workspace beta" in _line_for(text, "Lease lesson from beta")


def test_a_workspace_in_no_shared_initiative_is_not_in_the_derived_scope(world, memory, tmp_path):
    """AC1's negative half at the binding. `gamma` is a registered workspace
    that joins no initiative with this ticket."""
    session, alpha, ticket, run = world
    make_workspace(session, slug=OUTSIDE)
    _learning(memory, FOREIGN, "Lease lesson from beta")
    _learning(memory, OUTSIDE, "Lease lesson from gamma")

    text = _inherited(session, alpha, ticket, run, memory, tmp_path)

    assert "Lease lesson from beta" in text
    assert "Lease lesson from gamma" not in text


def test_the_checkouts_own_workspace_leads_the_derived_scope(world, memory, tmp_path):
    """The own slug is what both the AC2 tiebreak and the AC4 partition key
    on, and it is the CHECKOUT's slug — not "the slug that was requested",
    which `mcp/memory_tools.py` records as the first and wrong answer on the
    pull path."""
    session, alpha, ticket, run = world
    _learning(memory, OWN, "Lease lesson from alpha")
    _learning(memory, FOREIGN, "Lease lesson from beta")

    text = _inherited(session, alpha, ticket, run, memory, tmp_path)

    # Both halves, in one briefing: asserting only that the own row carries no
    # label passes vacuously while no label exists anywhere.
    assert "from workspace" not in _line_for(text, "Lease lesson from alpha")
    assert "from workspace beta" in _line_for(text, "Lease lesson from beta")


# ==========================================================================
# AC8 — no call site is left on the single-slug spelling
# ==========================================================================

_TARGETS = ("recall_related", "build_inherited_wisdom")


def _python_sources() -> list[Path]:
    server = Path(loregarden.__file__).parent.parent
    return [*(server / "loregarden").rglob("*.py"), *(server / "tests").rglob("*.py")]


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return getattr(func, "id", "")


def test_both_entry_points_require_a_slug_list_and_keep_no_single_slug_spelling():
    """AC8 at the signature. `recall_related` carries `workspace_slug: str = ""`
    today — a DEFAULT, which is the shape that lets a caller be missed in
    silence. `workspace_slugs` is required, and a default of `[]` or `[""]`
    would be the dual path posture `internal` forbids."""
    for owner, name in (
        (AgentMemoryService, "recall_related"),
        (inherited_wisdom, "build_inherited_wisdom"),
    ):
        params = inspect.signature(getattr(owner, name)).parameters
        assert "workspace_slug" not in params, f"{name} still carries the single-slug spelling"
        assert "workspace_slugs" in params, f"{name} takes no slug list"
        assert params["workspace_slugs"].default is inspect.Parameter.empty, (
            f"{name}'s scope has a default; an unnamed scope is a shim wearing a default"
        )


def test_no_call_site_anywhere_in_the_tree_passes_the_single_slug_spelling():
    """AC8 as a CLASS criterion, answered by a fresh walk of the tree rather
    than by the spec's census of 12 files / 108 call sites — the plan's own
    list said 2, and a maintained list is what went stale.

    Derived from the calls, like `test_the_agent_facing_reader_census_is_derived`:
    a thirteenth file added later reds this instead of passing review.
    """
    offenders: list[str] = []
    for path in _python_sources():
        text = path.read_text(encoding="utf-8")
        # A call `_call_name` resolves to a target names it in the text, so a
        # file naming neither cannot hold one; skipping its parse is what keeps
        # this walk of ~3,000 files inside the per-test ceiling.
        if not any(target in text for target in _TARGETS):
            continue
        for node in ast.walk(ast.parse(text, filename=str(path))):
            if not isinstance(node, ast.Call) or _call_name(node) not in _TARGETS:
                continue
            where = f"{path.name}:{node.lineno}"
            if any(kw.arg == "workspace_slug" for kw in node.keywords):
                offenders.append(f"{where} passes workspace_slug=")
            positional = node.args[1:2]
            if positional and isinstance(positional[0], ast.Constant):
                if isinstance(positional[0].value, str):
                    offenders.append(f"{where} passes a bare slug string positionally")

    assert offenders == []
