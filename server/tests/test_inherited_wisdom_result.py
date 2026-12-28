"""The briefing reports what the stores WERE, not what its row counts imply.

`build_inherited_wisdom` returns an `InheritedWisdom` fact record rather than a
string. These tests pin S3 (`store_readiness`, `MemoryStoreReadError`) and S4
(the twelve reported fields) of the ticket spec — the layer below the telemetry
row, so a defect here is diagnosed as a briefing defect rather than as an
aggregate that reads oddly.

Nothing in this module touches the control-plane database: the module under test
imports no DB module and must stay that way.
"""

import re
from functools import partial
from unittest.mock import patch

import pytest
from loregarden.agents import inherited_wisdom
from loregarden.agents.inherited_wisdom import (
    CUT_MARKER,
    LEARNINGS_SHARE,
    MAX_WISDOM_CHARS,
    InheritedWisdom,
    build_inherited_wisdom,
)
from loregarden.models.domain import MemoryStoreKind, MemoryStoreState
from loregarden.models.domain.enums import MemoryBriefingOutcome
from loregarden.services.memory_briefing_telemetry import classify
from loregarden.services.memory_errors import MemoryStoreReadError
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import MemoryGraphStore, ObsidianMemoryStore
from tests.memory_helpers import briefing_ticket

_REALISTIC_TITLE = "Cap how fast a trusted MCP server can be called"
_MATCHING_BODY = (
    "A throttled server returns early, so the trusted retry loop is called "
    "again before the fast path clears."
)
# Overlaps nothing in _REALISTIC_TITLE: seeded to give the graph file a reason
# to exist without giving the briefing anything to surface.
_UNRELATED_BODY = "Sprite atlas packing prefers power-of-two pages for older drivers."


# The shared factory, defaulted to the title the R4 fixtures use: a multi-word
# title whose terms really overlap the seeded notes, so a briefing that comes
# back empty means the retrieval was empty rather than the query being unlucky.
_ticket = partial(briefing_ticket, title=_REALISTIC_TITLE)


def _both(tmp_path) -> AgentMemoryService:
    return AgentMemoryService(
        obsidian=ObsidianMemoryStore(tmp_path / "vault"),
        graph_sqlite_base=tmp_path / "graph" / "memory.db",
    )


def _nothing_configured() -> AgentMemoryService:
    """S8 case 4 — the fixture shape no existing test builds.

    `_memory`, `_obsidian_only` and `_graph_only` each leave at least one live
    store, so the most likely real degradation — a box where neither backend is
    configured at all — is invisible to the suite that predates this ticket.
    """
    return AgentMemoryService(obsidian=None, graph_sqlite_base=None)


def _wrong_graph_path(tmp_path) -> AgentMemoryService:
    """S8 case 4b — a graph path naming a file that does not exist."""
    return AgentMemoryService(obsidian=None, graph_sqlite_base=tmp_path / "nope" / "memory.db")


# ---------------------------------------------------------------------------
# S3 — store_readiness, and the ordering requirement it exists to satisfy.
# ---------------------------------------------------------------------------


def test_store_readiness_reports_a_graph_file_that_does_not_exist_as_unconfigured(tmp_path):
    """AC2 — a store that was never there must not read as a store that was."""
    memory = _wrong_graph_path(tmp_path)

    assert memory.store_readiness(workspace_slug="lg") == {
        MemoryStoreKind.CHECKPOINTS: MemoryStoreState.UNCONFIGURED,
        MemoryStoreKind.VAULT: MemoryStoreState.UNCONFIGURED,
        MemoryStoreKind.GRAPH: MemoryStoreState.UNCONFIGURED,
    }


def test_store_readiness_reports_a_real_graph_file_as_read(tmp_path):
    """The positive control for the test above. Without it an implementation
    that hardcodes UNCONFIGURED for every graph passes."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    assert memory.store_readiness(workspace_slug="lg") == {
        MemoryStoreKind.CHECKPOINTS: MemoryStoreState.READ,
        MemoryStoreKind.VAULT: MemoryStoreState.READ,
        MemoryStoreKind.GRAPH: MemoryStoreState.READ,
    }


def test_readiness_is_sampled_before_the_lookup_creates_the_graph_file(tmp_path):
    """AC2, and the single easiest way to silently fail this ticket.

    `MemoryGraphStore.__init__` mkdirs its parent and runs `_init_schema`, so the
    briefing's own lookup CREATES the database it was asked to read. A readiness
    sample taken after the lookups therefore always reports GRAPH=read, and a
    silently absent store becomes indistinguishable from a real empty one — the
    exact defect this ticket exists to remove.

    **CHANGED by lg-carry-product-3288 (AC6), deliberately.** This test used to
    assert the file DID exist afterwards, as its proof that the sample preceded
    the lookup. Per-slug readiness gating removes that: a slug whose graph is
    not READ is skipped, so no slug in the scope — the caller's own included —
    has a file created for it. The stronger property replaces the proof, and it
    is the one AC6 states; the two assertions are mutually exclusive, so the old
    one is changed rather than worked around.
    """
    graph_path = tmp_path / "nope" / "memory.db"
    memory = AgentMemoryService(obsidian=None, graph_sqlite_base=graph_path)
    assert not (tmp_path / "nope" / "lg" / "memory.db").exists()

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.UNCONFIGURED
    assert not (tmp_path / "nope" / "lg").exists(), "a store that was never there stays absent"


def test_a_slug_in_the_scope_with_no_graph_file_has_none_created_for_it(tmp_path):
    """lg-carry-product-3288 AC6 — the same ordering requirement as the test
    above, one slug wider, and the single easiest way to fail this ticket
    while every other criterion passes.

    Sampling readiness ONCE before the loop satisfies the sibling test above
    and still mkdirs and `_init_schema`s a `memory.db` in every initiative
    workspace that has none, the moment `graph_for_workspace` is called for
    it. "Silently absent" is then written down as "read, and empty" in every
    one of them (cf. lg-carry-product-1375).

    Checked on the filesystem rather than through the service: constructing a
    store to ask whether one exists is the defect. `lg` is seeded so the
    briefing really does run its graph leg — a scope that read nothing at all
    would also create nothing.
    """
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    memory = AgentMemoryService(obsidian=None, graph_sqlite_base=base)
    memory.upsert_memory(title=_REALISTIC_TITLE, body=_MATCHING_BODY, workspace_slug="lg")

    result = build_inherited_wisdom(_ticket(), ["lg", "sibling"], memory=memory)

    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.READ
    assert not (base.parent / "sibling" / "memory.db").exists()
    assert not (base.parent / "sibling").exists(), "not even the directory"


def test_a_scope_whose_own_workspace_is_graphless_still_reads_its_siblings(tmp_path):
    """BREAKER for AC6: readiness sampled for the FIRST slug only and reused
    for the rest passes the test above. Here the caller's own workspace has no
    store and the sibling does, so a shared sample returns nothing and creates
    nothing — indistinguishable from a healthy empty scope."""
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    memory = AgentMemoryService(obsidian=None, graph_sqlite_base=base)
    memory.upsert_memory(title=_REALISTIC_TITLE, body=_MATCHING_BODY, workspace_slug="sibling")

    result = build_inherited_wisdom(_ticket(), ["lg", "sibling"], memory=memory)

    assert _REALISTIC_TITLE in result.text
    assert not (base.parent / "lg").exists()


def test_a_service_with_no_configured_store_reports_every_store_unconfigured(tmp_path):
    """AC2 / S8 case 4 — no vault, no graph, no errors, and no pretence."""
    result = build_inherited_wisdom(_ticket(), ["lg"], memory=_nothing_configured())

    assert result.store_states == {
        MemoryStoreKind.CHECKPOINTS: MemoryStoreState.UNCONFIGURED,
        MemoryStoreKind.VAULT: MemoryStoreState.UNCONFIGURED,
        MemoryStoreKind.GRAPH: MemoryStoreState.UNCONFIGURED,
    }
    assert result.store_errors == ()
    assert result.text == ""


# ---------------------------------------------------------------------------
# S3 — MemoryStoreReadError labels the store that failed, at the raise point.
# ---------------------------------------------------------------------------


def test_recall_related_ignores_a_failing_vault_list_notes(tmp_path):
    """Cutover R5 — durable recall does not open Obsidian, so a vault list_notes
    failure must not raise MemoryStoreReadError(VAULT)."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(ObsidianMemoryStore, "list_notes", side_effect=OSError("vault unavailable")):
        ranked = memory.recall_related(_MATCHING_BODY, workspace_slugs=["lg"], limit=5)

    assert ranked
    assert all(row["source"] == "sqlite" for row in ranked)


def test_recall_related_labels_a_failing_graph_read(tmp_path):
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(MemoryGraphStore, "list_nodes", side_effect=OSError("graph unavailable")):
        with pytest.raises(MemoryStoreReadError) as caught:
            memory.recall_related(_MATCHING_BODY, workspace_slugs=["lg"], limit=5)

    assert caught.value.store == MemoryStoreKind.GRAPH
    assert type(caught.value.__cause__) is OSError


# ---------------------------------------------------------------------------
# S4 / S8 — the reported fields, case by case.
# ---------------------------------------------------------------------------


def test_a_briefing_with_content_reports_its_size_and_healthy_stores(tmp_path):
    """S8 case 1 — BUILT. Every figure AC1 names is populated.

    Cutover R8: durable memory/learning recall is GRAPH-only (`_RECALL_STORES`).
    VAULT may still show READ from readiness/checkpoints, but must not be a
    durable-recall store.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(
        title="Retry budget for throttled tools", body=_MATCHING_BODY, workspace_slug="lg"
    )

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.chars_injected > 0
    assert result.chars_injected == len(result.text)
    assert result.pre_truncation_chars >= result.chars_injected
    assert result.truncated is False
    assert result.learnings_injected == 1
    assert result.query_had_terms is True
    assert result.store_errors == ()
    assert result.elapsed_ms >= 0
    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.READ
    assert result.store_states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.READ
    from loregarden.agents import inherited_wisdom as iw

    assert MemoryStoreKind.GRAPH in iw._RECALL_STORES
    assert MemoryStoreKind.VAULT not in iw._RECALL_STORES


def test_a_read_store_with_nothing_to_say_reports_read_and_zero(tmp_path):
    """S8 case 2 — EMPTY. The stores were genuinely read; they held no match.

    Its positive control is the BUILT test above: same fixture shape, same
    query, one seeded matching note apart. Without that pairing an
    implementation that reports 'read and zero' whenever the text is empty
    passes this on its own.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(title="Atlas packing", body=_UNRELATED_BODY, workspace_slug="lg")

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.text == ""
    assert result.chars_injected == 0
    assert result.pre_truncation_chars == 0
    assert result.truncated is False
    assert result.checkpoints_injected == 0
    assert result.learnings_injected == 0
    assert result.query_had_terms is True
    assert result.store_errors == ()
    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.READ
    assert result.store_states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.READ


def test_an_all_stopword_query_leaves_the_recall_stores_not_queried(tmp_path):
    """S8 case 2b / Cutover R8 — `recall_related` returns before touching GRAPH
    when the query tokenises to no terms. Only GRAPH is a durable recall store;
    VAULT stays readiness-READ (checkpoints may still use it) and is not flipped
    via `_RECALL_STORES`.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")
    ticket = _ticket(title="That which should be used", description="This one could also update")

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory)

    assert result.query_had_terms is False
    assert result.store_errors == ()
    assert result.store_states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.READ
    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.NOT_QUERIED
    from loregarden.agents import inherited_wisdom as iw

    assert MemoryStoreKind.VAULT not in iw._RECALL_STORES


def test_an_empty_title_and_description_report_no_query_terms(tmp_path):
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    result = build_inherited_wisdom(_ticket(title="", description=""), ["lg"], memory=memory)

    assert result.text == ""
    assert result.query_had_terms is False


def test_an_unreadable_vault_list_notes_does_not_take_down_graph_recall(tmp_path):
    """Cutover R5/R8 — durable recall no longer walks vault list_notes, so an
    OSError there must not erase GRAPH hits or be reported as the memory store.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(ObsidianMemoryStore, "list_notes", side_effect=OSError("vault unavailable")):
        result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert "Retry budget" in result.text
    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.READ
    assert result.store_errors == ()


def test_an_unreadable_graph_is_named_as_the_graph(tmp_path):
    """S8 case 3b — AC2 / Cutover R8 — durable recall errors name GRAPH."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(MemoryGraphStore, "list_nodes", side_effect=OSError("graph unavailable")):
        result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.store_errors == ("graph:OSError",)
    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.ERRORED
    assert "Retry budget" not in result.text


def test_a_failing_checkpoint_vault_and_a_failing_graph_are_distinguishable(tmp_path):
    """AC2 / Cutover R8 — checkpoint vault failures and graph recall failures
    must stay labelled differently. list_notes is no longer on the durable
    recall path, so the vault half of this distinction is checkpoints_dir.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(ObsidianMemoryStore, "checkpoints_dir", side_effect=OSError("boom")):
        from_vault = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)
    with patch.object(MemoryGraphStore, "list_nodes", side_effect=OSError("boom")):
        from_graph = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert from_vault.store_errors != from_graph.store_errors
    assert from_vault.store_errors == ("checkpoints:OSError",)
    assert from_graph.store_errors == ("graph:OSError",)


def test_an_unreadable_checkpoint_directory_is_named_as_the_checkpoints_store(tmp_path):
    """S8 case 3c — the checkpoint lookup raises a bare exception rather than a
    labelled one, so the fallback label must still name its own store."""
    memory = _both(tmp_path)

    with patch.object(ObsidianMemoryStore, "checkpoints_dir", side_effect=OSError("vault stalled")):
        result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.store_errors == ("checkpoints:OSError",)
    assert result.store_states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.ERRORED


def test_a_service_that_cannot_be_built_reports_every_store_errored():
    """S8 case 3d — AC2. Today this path returns "", which is exactly the
    ticket's opening scenario: a box whose vault env var is unset reports zero
    errors forever."""
    with patch.object(AgentMemoryService, "from_settings", side_effect=RuntimeError("no vault")):
        result = build_inherited_wisdom(_ticket(), ["lg"])

    assert result.store_errors == ("service:RuntimeError",)
    assert result.store_states == {
        MemoryStoreKind.CHECKPOINTS: MemoryStoreState.ERRORED,
        MemoryStoreKind.VAULT: MemoryStoreState.ERRORED,
        MemoryStoreKind.GRAPH: MemoryStoreState.ERRORED,
    }
    assert result.text == ""
    assert result.chars_injected == 0


def test_a_working_service_factory_reports_no_store_errors(tmp_path):
    """The positive control for the test above."""
    memory = _both(tmp_path)

    with patch.object(AgentMemoryService, "from_settings", return_value=memory):
        result = build_inherited_wisdom(_ticket(), ["lg"])

    assert result.store_errors == ()


# ---------------------------------------------------------------------------
# S4 — truncation is measured against the pre-truncation length, never against
# the sliced one.
# ---------------------------------------------------------------------------


def _seeded_checkpoint_service(tmp_path, *, entries: int, entry: str) -> AgentMemoryService:
    memory = _both(tmp_path)
    for i in range(entries):
        memory.append_checkpoint(
            ticket_id="42-add-rate-limiting",
            workspace_slug="lg",
            run_id=f"run_{i}",
            entry=entry,
        )
    return memory


def test_a_briefing_landing_exactly_on_the_bound_is_not_truncated(tmp_path):
    """S4 — `truncated` is `pre_truncation_chars > max_chars`. Writing it as
    `len(text) == max_chars` reports every briefing that happens to land on the
    bound as truncated, and the flag stops meaning 'context was lost'."""
    memory = _seeded_checkpoint_service(tmp_path, entries=3, entry="x" * 200)
    full = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=100_000)
    exact = full.pre_truncation_chars
    assert exact > 0

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=exact)

    assert result.truncated is False
    assert result.chars_injected == exact
    assert result.pre_truncation_chars == exact


def test_a_briefing_one_character_over_the_bound_is_truncated(tmp_path):
    memory = _seeded_checkpoint_service(tmp_path, entries=3, entry="x" * 200)
    full = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=100_000)
    exact = full.pre_truncation_chars

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=exact - 1)

    assert result.truncated is True
    assert result.pre_truncation_chars == exact
    assert result.chars_injected == exact - 1


# ---------------------------------------------------------------------------
# lg-improved-memory-2772 — long checkpoints cannot push the learnings out, and
# the counts describe the text rather than what recall found.
# ---------------------------------------------------------------------------

_LESSONS = 5


def _long_checkpoints_and_lessons(
    tmp_path, *, chars: int, lessons: int = _LESSONS
) -> AgentMemoryService:
    memory = _both(tmp_path)
    for i in range(6):
        memory.append_checkpoint(
            ticket_id="42-add-rate-limiting",
            workspace_slug="lg",
            run_id=f"run_{i}",
            entry=f"checkpoint-{i} " + "x" * chars,
        )
    for i in range(lessons):
        memory.upsert_memory(
            title=f"lesson-{i}", body=f"{_MATCHING_BODY} {'y ' * 60}", workspace_slug="lg"
        )
    return memory


def _in_text(result, stem: str, count: int) -> int:
    return sum(f"{stem}-{i}" in result.text for i in range(count))


def test_long_checkpoints_do_not_push_learnings_out(tmp_path):
    memory = _long_checkpoints_and_lessons(tmp_path, chars=5000)

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.truncated
    assert _in_text(result, "lesson", _LESSONS) == result.learnings_injected == _LESSONS
    # The checkpoints take the rest of the cap, newest first, and say they were cut.
    assert "checkpoint-5" in result.text
    assert result.chars_injected == MAX_WISDOM_CHARS
    assert CUT_MARKER in result.text
    assert result.text.index(CUT_MARKER) < result.text.index("### Related learnings")


def test_a_briefing_that_fits_is_not_marked_as_cut(tmp_path):
    memory = _long_checkpoints_and_lessons(tmp_path, chars=50)

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert not result.truncated
    assert CUT_MARKER not in result.text


def test_learnings_take_the_room_short_checkpoints_leave(tmp_path):
    """The share is a floor, not a ceiling."""
    memory = _long_checkpoints_and_lessons(tmp_path, chars=20)
    full = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=100_000)
    cap = full.pre_truncation_chars - 1
    assert len(full.text) - full.text.index("### Related learnings") > cap // LEARNINGS_SHARE

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=cap)

    assert (result.learnings_injected, result.checkpoints_injected) == (_LESSONS, 6)
    assert CUT_MARKER not in result.text
    assert result.chars_injected == cap


def test_long_learnings_are_shortened_and_short_ones_kept_whole(tmp_path):
    """Real titles reach 1,841 characters; five of them overrun the share."""
    memory = _long_checkpoints_and_lessons(tmp_path, chars=5000, lessons=3)
    for i in range(3, _LESSONS):
        memory.upsert_memory(
            title=f"lesson-long-{i} " + "z" * 5000, body=_MATCHING_BODY, workspace_slug="lg"
        )

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    section = result.text[result.text.index("### Related learnings") :].splitlines()[1:]
    assert len(section) == result.learnings_injected == _LESSONS
    long = [line for line in section if "lesson-long" in line]
    short = [line for line in section if "lesson-long" not in line]
    assert len(long) == 2
    assert all(line.endswith("…") and len(line) > 800 for line in long)
    assert not any(line.endswith("…") for line in short)
    assert len(result.text) <= MAX_WISDOM_CHARS


def test_the_section_counts_what_it_shows_at_every_single_cap():
    """Every cap, so one landing exactly on an entry's boundary is among them."""
    checkpoints = [f"checkpoint-{i} " + "x" * 60 for i in range(4)]
    lessons = [f"- **lesson-{i}** " + "y" * 220 for i in range(3)]
    full = inherited_wisdom._assemble(checkpoints, lessons, 100_000).full_chars

    for cap in range(full + 2):
        section = inherited_wisdom._assemble(checkpoints, lessons, cap)
        assert len(section.text) <= cap
        assert section.learnings == len(re.findall(r"\n- \*\*lesson-", section.text)), cap
        assert section.checkpoints == len(re.findall(r"\n- (?!\*\*).", section.text)), cap


def test_the_counts_are_what_the_text_holds_at_every_cap(tmp_path):
    memory = _long_checkpoints_and_lessons(tmp_path, chars=300)
    full = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=100_000)

    for cap in range(0, full.pre_truncation_chars + 50, 37):
        result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory, max_chars=cap)
        assert len(result.text) == result.chars_injected <= cap
        assert result.learnings_injected == len(result.learning_node_ids)
        assert result.learnings_injected == _in_text(result, "lesson", _LESSONS), cap
        # A bullet with at least one character after its marker is a checkpoint shown.
        shown = re.findall(r"\n- (?!\*\*lesson).", result.text)
        assert result.checkpoints_injected == len(shown), cap
        assert result.truncated == (full.pre_truncation_chars > cap)


# ---------------------------------------------------------------------------
# S4 — the counters plateau at their caps, so saturation is what stops a flat
# five reading as a healthy corpus.
# ---------------------------------------------------------------------------


def test_checkpoints_saturated_is_false_below_the_cap(tmp_path):
    memory = _seeded_checkpoint_service(tmp_path, entries=1, entry="Chose a token bucket.")

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.checkpoints_injected == 1
    assert result.checkpoints_saturated is False


def test_checkpoints_saturated_is_true_at_the_cap(tmp_path):
    memory = _seeded_checkpoint_service(tmp_path, entries=9, entry="Chose a token bucket.")

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.checkpoints_injected == 6
    assert result.checkpoints_saturated is True


def test_learnings_saturated_is_true_at_the_cap(tmp_path):
    memory = _both(tmp_path)
    for i in range(7):
        memory.upsert_memory(title=f"Retry budget {i}", body=_MATCHING_BODY, workspace_slug="lg")

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.learnings_injected == 5
    assert result.learnings_saturated is True


def test_learnings_saturated_is_false_below_the_cap(tmp_path):
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.learnings_injected == 1
    assert result.learnings_saturated is False


# ---------------------------------------------------------------------------
# S4 — the canonical not-attempted value, and the never-raises property.
# ---------------------------------------------------------------------------


def test_not_attempted_is_a_zeroed_record_with_no_store_states():
    """The single value the verify seam records. Its store_states is empty
    because no store was consulted — not because three stores read as nothing.
    """
    result = InheritedWisdom.not_attempted()

    assert result.text == ""
    assert result.checkpoints_injected == 0
    assert result.learnings_injected == 0
    assert result.checkpoints_saturated is False
    assert result.learnings_saturated is False
    assert result.query_had_terms is False
    assert result.chars_injected == 0
    assert result.pre_truncation_chars == 0
    assert result.truncated is False
    assert result.store_states == {}
    assert result.store_errors == ()
    assert result.elapsed_ms == 0


def test_the_briefing_still_never_raises_when_every_lookup_explodes(tmp_path):
    """The never-fatal property survives the return-type change.

    Both failing stores must survive into the record, sorted: `store_errors` is
    a tuple the telemetry row is comma-joined from, and an implementation that
    reports only the first failure, or reports them in whichever order the
    lookups happened to run, sends an operator after one broken system while the
    other stays invisible. Single-store cases cannot see either defect.

    Cutover R5/R8 — durable recall is GRAPH; checkpoints remain vault-native.

    The graph is SEEDED first (lg-carry-product-3288): per-slug readiness now
    gates the graph leg, so a slug whose graph file does not exist is skipped
    rather than read, and an unseeded fixture would report the graph
    UNCONFIGURED — correctly — instead of exercising the failure this test is
    about. `_UNRELATED_BODY` gives the file a reason to exist and the briefing
    nothing to surface.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(title="Sprite atlas", body=_UNRELATED_BODY, workspace_slug="lg")

    with (
        patch.object(MemoryGraphStore, "list_nodes", side_effect=OSError("boom")),
        patch.object(ObsidianMemoryStore, "checkpoints_dir", side_effect=OSError("boom")),
    ):
        result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.text == ""
    assert result.store_errors == ("checkpoints:OSError", "graph:OSError")
    assert result.store_states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.ERRORED
    assert result.store_states[MemoryStoreKind.GRAPH] == MemoryStoreState.ERRORED


def test_elapsed_ms_covers_the_assembly_it_measures(tmp_path):
    """AC1 names elapsed ms as one of the six figures. A slow store must move it,
    so a hardcoded zero cannot pass.

    The store is slow on the clock the measurement reads, not on the wall: the
    figure is then exactly the store's cost, where a real sleep gave only a lower
    bound that a loaded machine stretched."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")
    real_list_nodes = MemoryGraphStore.list_nodes
    now = [1_000.0]

    def slow(self, **kwargs):
        now[0] += 0.25
        return real_list_nodes(self, **kwargs)

    with (
        patch.object(inherited_wisdom, "perf_counter", lambda: now[0]),
        patch.object(MemoryGraphStore, "list_nodes", slow),
    ):
        result = build_inherited_wisdom(_ticket(), ["lg"], memory=memory)

    assert result.elapsed_ms == 250


# ---------------------------------------------------------------------------
# 545 — the vault is stat'd, not inferred from being configured.
#
# `store_readiness` reported VAULT=READ from `self.obsidian` being non-None,
# contradicting its own docstring ("sampled from configuration *and the
# filesystem*"). The graph beside it has always stat'd. The consequence is the
# defect 183 exists to remove, one level down: `classify` returns EMPTY the
# moment anything reads, so a vault pointed at a path that does not exist made
# the operator read "the vault was there and had nothing to say" when the truth
# was "the vault path is wrong".
# ---------------------------------------------------------------------------


def _missing_vault(tmp_path) -> AgentMemoryService:
    """Configured, and pointing at a directory nobody created."""
    return AgentMemoryService(obsidian=ObsidianMemoryStore(tmp_path / "nope" / "vault"))


def test_a_vault_path_that_does_not_exist_is_not_read(tmp_path):
    """The defect itself. Before this, both kinds reported READ."""
    memory = _missing_vault(tmp_path)

    states = memory.store_readiness(workspace_slug="lg")

    assert states[MemoryStoreKind.VAULT] == MemoryStoreState.UNCONFIGURED
    assert states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.UNCONFIGURED


def test_a_vault_directory_that_exists_is_read(tmp_path):
    """The positive control. Without it, "always UNCONFIGURED" passes the above.

    Note it is the vault *root* that decides. The subdirectories are created on
    first write, so a vault that exists and has never been written to is
    genuinely readable and genuinely empty — which is EMPTY, correctly, and is
    not the case this ticket is about.
    """
    vault = tmp_path / "vault"
    vault.mkdir()
    memory = AgentMemoryService(obsidian=ObsidianMemoryStore(vault))

    states = memory.store_readiness(workspace_slug="lg")

    assert states[MemoryStoreKind.VAULT] == MemoryStoreState.READ
    assert states[MemoryStoreKind.CHECKPOINTS] == MemoryStoreState.READ


def test_a_missing_vault_classifies_as_no_store_rather_than_empty(tmp_path):
    """The operator-visible consequence, which is the whole point of the fix.

    `classify` returns NO_STORE only when *nothing* read. A phantom VAULT=READ
    was the single READ in the set, so every such briefing came back EMPTY —
    the one outcome that asserts a store was consulted.
    """
    memory = _missing_vault(tmp_path)
    states = memory.store_readiness(workspace_slug="lg")

    outcome = classify(InheritedWisdom(text="", store_states=states), skipped=False)

    assert outcome == MemoryBriefingOutcome.NO_STORE


def test_sampling_readiness_does_not_create_the_vault_it_asks_about(tmp_path):
    """The ticket's named way to fail this fix while passing every test above.

    Readiness is sampled *before* the lookups precisely because constructing a
    store creates what readiness is asking about. A stat routed through a helper
    that mkdirs — several in this module do — would reintroduce that bug at the
    vault instead of the graph, and would still report UNCONFIGURED on the first
    call, so only the filesystem can tell.
    """
    vault = tmp_path / "nope" / "vault"
    memory = AgentMemoryService(obsidian=ObsidianMemoryStore(vault))

    memory.store_readiness(workspace_slug="lg")

    assert not vault.exists(), "sampling readiness created the vault it was asked about"
    assert not vault.parent.exists(), "sampling readiness created the vault's parent"


def test_the_graph_store_had_no_symmetric_gap(tmp_path):
    """AC4, recorded rather than assumed: the graph already stat'd its file.

    The ticket asks whether the same gap exists on the graph side. It does not —
    `store_readiness` has always tested `graph_path.is_file()` — and this pins
    that the two sides now agree, so a later refactor cannot quietly make the
    graph infer from configuration the way the vault did.
    """
    memory = AgentMemoryService(obsidian=None, graph_sqlite_base=tmp_path / "nope" / "memory.db")

    states = memory.store_readiness(workspace_slug="lg")

    assert states[MemoryStoreKind.GRAPH] == MemoryStoreState.UNCONFIGURED
    assert not (tmp_path / "nope").exists(), "sampling readiness created the graph's directory"
