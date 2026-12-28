"""Prior decisions reach a stage without it having to go looking (#5)."""

import logging
from pathlib import Path
from unittest.mock import Mock, patch

import loregarden
import pytest
from loregarden.agents.inherited_wisdom import (
    _MAX_CHECKPOINTS,
    _MAX_MEMORY_HITS,
    MAX_WISDOM_CHARS,
    build_inherited_wisdom,
)
from loregarden.models.domain import GroundingVerdict, MemoryRelationType
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import MemoryGraphStore, ObsidianMemoryStore
from loregarden.services.symbol_map.grounding import ClaimGrounding, GroundingCheck
from tests.memory_helpers import briefing_ticket as _ticket
from tests.memory_helpers import frozen_clock


def _memory(tmp_path) -> AgentMemoryService:
    return AgentMemoryService(obsidian=ObsidianMemoryStore(tmp_path), graph_sqlite_base=None)


def test_checkpoints_from_earlier_stages_are_surfaced(tmp_path):
    memory = _memory(tmp_path)
    ticket = _ticket()
    memory.append_checkpoint(
        ticket_id=ticket.external_id,
        workspace_slug="lg",
        run_id="run_1",
        entry="Chose a token bucket over a sliding window; simpler to reason about.",
    )

    text = build_inherited_wisdom(ticket, ["lg"], memory=memory).text
    assert "token bucket" in text
    assert "do not re-derive" in text


def test_checkpoints_are_found_under_either_identifier(tmp_path):
    """append_checkpoint slugs whatever id the caller passed, and the MCP tool
    accepts a UUID or an external id, so both spellings must resolve."""
    memory = _memory(tmp_path)
    ticket = _ticket()
    memory.append_checkpoint(
        ticket_id=ticket.id,
        workspace_slug="lg",
        run_id="run_1",
        entry="Recorded against the UUID form.",
    )
    assert "UUID form" in build_inherited_wisdom(ticket, ["lg"], memory=memory).text


def test_returns_empty_when_the_ticket_has_no_history(tmp_path):
    """An empty block drops out of the prompt entirely."""
    assert build_inherited_wisdom(_ticket(), ["lg"], memory=_memory(tmp_path)).text == ""


def test_output_is_capped(tmp_path):
    memory = _memory(tmp_path)
    ticket = _ticket()
    for i in range(12):
        memory.append_checkpoint(
            ticket_id=ticket.external_id,
            workspace_slug="lg",
            run_id=f"run_{i}",
            entry="x" * 900,
        )
    assert len(build_inherited_wisdom(ticket, ["lg"], memory=memory, max_chars=500).text) <= 500


def test_unreadable_memory_never_breaks_the_prompt():
    """The vault is optional and lives on synced network storage — a failure
    there must cost the section, not the run.

    The fake raises from `recall_related`, the entry point the briefing actually
    calls. It used to define `search` only: once the briefing stopped calling
    search(), the fake raised nothing, the test went green on an AttributeError,
    and the guard it exists to be stopped guarding anything.

    `== ""` alone still cannot tell those apart — `_safely` swallows an
    AttributeError from a missing method exactly as happily as the OSError this
    test is about. So the fake's entry point is a Mock and the call is asserted:
    that is what distinguishes 'the raise happened and was contained' from 'the
    briefing never got as far as raising'.
    """

    class Exploding(AgentMemoryService):
        """A real service — only its recall read is replaced.

        Subclassed rather than duck-typed: the briefing also samples
        `store_readiness`, and a bare stub would fail on the attribute rather
        than on the raise this test is about.
        """

        recall_related = Mock(side_effect=OSError("vault unavailable"))

    memory = Exploding(obsidian=None, graph_sqlite_base=None)
    assert build_inherited_wisdom(_ticket(), ["lg"], memory=memory).text == ""
    assert memory.recall_related.called


# ---------------------------------------------------------------------------
# R4 — the briefing queries by term overlap over title AND description.
#
# The old code passed ticket.title verbatim to a substring search, so a
# multi-word title essentially never matched and this section was dead. The
# tests below are parameterised over all three service shapes on purpose: every
# test above builds AgentMemoryService(graph_sqlite_base=None), and the graph
# half is where the live corpus mostly lives.
# ---------------------------------------------------------------------------

_REALISTIC_TITLE = "Cap how fast a trusted MCP server can be called"
_MATCHING_BODY = (
    "A throttled server returns early, so the trusted retry loop is called "
    "again before the fast path clears."
)
# The same content written the way agents actually write memory: opening with
# its own markdown heading, on top of the one `upsert_note` injects.
_HEADED_BODY = f"## Context\n{_MATCHING_BODY}"


def _obsidian_only(tmp_path) -> AgentMemoryService:
    return AgentMemoryService(
        obsidian=ObsidianMemoryStore(tmp_path / "vault"), graph_sqlite_base=None
    )


def _graph_only(tmp_path) -> AgentMemoryService:
    return AgentMemoryService(obsidian=None, graph_sqlite_base=tmp_path / "graph" / "memory.db")


def _both(tmp_path) -> AgentMemoryService:
    return AgentMemoryService(
        obsidian=ObsidianMemoryStore(tmp_path / "vault"),
        graph_sqlite_base=tmp_path / "graph" / "memory.db",
    )


_SERVICE_SHAPES = [_graph_only, _both]


@pytest.mark.parametrize("build_service", _SERVICE_SHAPES)
def test_a_learning_sharing_distinctive_terms_is_surfaced(tmp_path, build_service):
    """AC1 / AC4.1 — the regression this ticket exists for, run against
    graph-only and both. Vault-only memory writes fail closed after cutover."""
    memory = build_service(tmp_path)
    memory.upsert_memory(
        title="Retry budget for throttled tools",
        body=_MATCHING_BODY,
        workspace_slug="lg",
    )

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert "Retry budget for throttled tools" in text


@pytest.mark.parametrize("build_service", _SERVICE_SHAPES)
def test_the_surfaced_learning_does_not_contain_the_title_verbatim(tmp_path, build_service):
    """AC4.2 — states what the test above is a regression against. If the
    seeded note happened to contain the whole title as one contiguous
    substring, the old broken search would have found it too and the fixture
    would prove nothing."""
    memory = build_service(tmp_path)
    memory.upsert_memory(
        title="Retry budget for throttled tools",
        body=_MATCHING_BODY,
        workspace_slug="lg",
    )
    haystack = f"Retry budget for throttled tools\n{_MATCHING_BODY}".lower()
    assert _REALISTIC_TITLE.lower() not in haystack

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert "Retry budget for throttled tools" in text


def test_terms_from_the_description_alone_surface_a_learning(tmp_path):
    """AC4.3 — pins that the query is title + description. Catches an
    implementation that keeps reading ticket.title only: nothing in the title
    below overlaps the seeded note."""
    memory = _both(tmp_path)
    memory.upsert_memory(
        title="Retry budget for throttled tools",
        body=_MATCHING_BODY,
        workspace_slug="lg",
    )
    ticket = _ticket(
        title="Tidy the sprite atlas",
        description="The trusted server is called again once the throttled path clears.",
    )

    assert (
        "Retry budget for throttled tools"
        in build_inherited_wisdom(ticket, ["lg"], memory=memory).text
    )


def test_a_short_distinctive_note_outranks_a_long_generic_one(tmp_path):
    """AC4.4 — the anti-length-bias decoy. Overlap over an unbounded body ranks
    by note LENGTH, and the live vault spans 292B to 4157B. The long note is
    also the NEWER of the two, so an unbounded implementation ties on overlap
    and then wins the recency tiebreak — presence-only assertions cannot see
    that, ordering can."""
    memory = _both(tmp_path)
    padding = "generic filler prose about nothing much at all. " * 40
    with frozen_clock("2026-01-01T00:00:00+00:00"):
        memory.upsert_memory(
            title="Retry budget for throttled tools",
            body=_MATCHING_BODY,
            workspace_slug="lg",
        )
    with frozen_clock("2026-02-01T00:00:00+00:00"):
        memory.upsert_memory(
            title="Weekly notes",
            body="server " + padding + " trusted throttled called fast",
            workspace_slug="lg",
        )

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert "Weekly notes" in text
    assert text.index("Retry budget for throttled tools") < text.index("Weekly notes")


def test_a_shared_id_learning_appears_once(tmp_path):
    """AC4.5 / Cutover R2 — append_learning shares one node_id across graph and
    export, so recall surfaces a single briefing slot."""
    memory = _both(tmp_path)
    memory.append_learning(
        ticket_id="t-01",
        workspace_slug="lg",
        content=_MATCHING_BODY,
        title="Learning — t-01",
    )

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert text.count("- **Learning — t-01**") == 1


def test_a_learning_whose_body_opens_with_a_heading_appears_once(tmp_path):
    """AC4.7 — agent-written memory routinely opens with a heading. Shared-id
    export must still brief once."""
    memory = _both(tmp_path)
    memory.append_learning(
        ticket_id="t-02",
        workspace_slug="lg",
        content=_HEADED_BODY,
        title="Learning — t-02",
    )

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert text.count("- **Learning — t-02**") == 1


def test_graph_record_and_vault_export_bodies_match(tmp_path):
    """Cutover R2/R3 — export body matches the graph record (search returns the
    durable hit in graph[]; vault memory/learning peers are filtered from
    obsidian[])."""
    memory = _both(tmp_path)
    written = memory.append_learning(ticket_id="t-02", workspace_slug="lg", content=_HEADED_BODY)

    found = memory.search("throttled", workspace_slugs=["lg"])
    assert found["obsidian"] == []
    assert [n["body"] for n in found["graph"]] == [_HEADED_BODY]
    assert found["graph"][0]["id"] == written["graph"]["id"]
    export_path = (tmp_path / "vault") / written["obsidian"]["path"]
    assert _HEADED_BODY in export_path.read_text(encoding="utf-8")


def test_the_briefing_reads_the_graph_record_with_or_without_vault(tmp_path):
    """Cutover R5 — durable briefing comes from GRAPH. Graph-only and both
    shapes must agree; vault-only writes fail closed."""
    graph = _graph_only(tmp_path / "g")
    both = _both(tmp_path / "b")
    for memory in (graph, both):
        memory.append_learning(
            ticket_id="t-02", workspace_slug="lg", content=_HEADED_BODY, title="Learning — t-02"
        )

    ticket = _ticket(title=_REALISTIC_TITLE)
    from_graph = build_inherited_wisdom(ticket, ["lg"], memory=graph).text
    from_both = build_inherited_wisdom(ticket, ["lg"], memory=both).text

    assert from_graph == from_both
    assert from_graph.count("Learning — t-02") == 1


def test_the_newer_of_two_equally_matching_notes_comes_first(tmp_path):
    """AC4.6 / AC2 — the recency tiebreak, end to end. Catches an
    implementation with no tiebreak, whose order then falls out of list_notes'
    memory-directory-first concatenation."""
    memory = _both(tmp_path)
    with frozen_clock("2026-01-01T00:00:00+00:00"):
        memory.upsert_memory(title="Older note", body=_MATCHING_BODY, workspace_slug="lg")
    with frozen_clock("2026-02-01T00:00:00+00:00"):
        memory.upsert_memory(title="Newer note", body=_MATCHING_BODY, workspace_slug="lg")

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert text.index("Newer note") < text.index("Older note")


def test_an_empty_title_and_description_surface_nothing(tmp_path):
    """AC4.7 / AC4 — no query, no hits, no exception."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    assert (
        build_inherited_wisdom(_ticket(title="", description=""), ["lg"], memory=memory).text == ""
    )


def test_an_all_stopword_query_surfaces_nothing(tmp_path):
    """AC4.8 / AC4 — a query that tokenises to nothing must return no hits
    rather than matching everything or raising."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")
    ticket = _ticket(title="That which should be used", description="This one could also update")

    assert build_inherited_wisdom(ticket, ["lg"], memory=memory).text == ""


# ---------------------------------------------------------------------------
# R5 — the degradation guards, exercised over the new call path.
# ---------------------------------------------------------------------------


def test_an_unreadable_obsidian_vault_does_not_block_graph_recall(tmp_path):
    """Cutover R5 — durable recall is GRAPH-only. A vault list_notes failure
    must not take the learnings section down when the graph record is readable.
    """
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(ObsidianMemoryStore, "list_notes", side_effect=OSError("vault unavailable")):
        text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text

    assert "Retry budget" in text
    assert "### Related learnings" in text


def test_an_unreadable_memory_graph_costs_only_the_section(tmp_path):
    """AC5.3 — the Obsidian-side guard cannot cover the graph read, which is
    new surface on a per-workspace SQLite file that may not exist yet."""
    memory = _both(tmp_path)
    memory.upsert_memory(title="Retry budget", body=_MATCHING_BODY, workspace_slug="lg")

    with patch.object(MemoryGraphStore, "list_nodes", side_effect=OSError("graph unavailable")):
        text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text

    assert "Retry budget" not in text
    assert "### Related learnings" not in text


@pytest.mark.parametrize("build_service", _SERVICE_SHAPES)
def test_a_discredited_learning_is_absent_from_the_briefing(tmp_path, build_service):
    """A node marked wrong must not flow into inherited wisdom, on every store shape."""
    memory = build_service(tmp_path)
    created = memory.upsert_memory(
        title="Retry budget for throttled tools",
        body=_MATCHING_BODY,
        workspace_slug="lg",
    )
    node_id = (created.get("graph") or created["obsidian"])["id"]
    memory.upsert_memory(
        node_id=node_id,
        title="Retry budget for throttled tools",
        body=_MATCHING_BODY,
        workspace_slug="lg",
        discredited=True,
    )

    text = build_inherited_wisdom(_ticket(title=_REALISTIC_TITLE), ["lg"], memory=memory).text
    assert "Retry budget for throttled tools" not in text


#: The checkpoint protocol's own entry template, written the way an agent does
#: when it emits markdown rather than the template's `\n`-joined literal. Four
#: fields separated by blank lines — which was four entries until they were
#: delimited.
def _protocol_entry(label: str) -> str:
    return (
        f"### [42-add-rate-limiting] Implement — {label}\n\n"
        f"**Would have asked:** what should the {label} bound be?\n\n"
        f"**Assumption made:** the conservative one\n\n"
        "**Confidence:** high"
    )


def test_a_multi_paragraph_checkpoint_is_one_entry(tmp_path):
    """A blank line inside an entry is not an entry boundary.

    It was: `append_checkpoint` separated entries with a blank line and the read
    split on one, so a protocol-shaped checkpoint arrived as four entries — a
    bare `###` heading, two fields, and `**Confidence:** high` — three of which
    carry no information and all four of which spend a slot of the cap.
    """
    memory = _memory(tmp_path)
    ticket = _ticket()
    memory.append_checkpoint(
        ticket_id=ticket.external_id,
        workspace_slug="lg",
        run_id="run_1",
        entry=_protocol_entry("token bucket"),
    )

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory)
    assert result.checkpoints_injected == 1
    assert "**Confidence:** high" in result.text


def test_the_cap_counts_checkpoints_not_paragraphs(tmp_path):
    """Six protocol-shaped checkpoints all reach the prompt.

    Splitting on blank lines spent the whole six-slot cap on the first one and a
    half, so the five earlier decisions this exists to carry were evicted by
    fragments of the sixth.
    """
    memory = _memory(tmp_path)
    ticket = _ticket()
    labels = [f"decision-{i}" for i in range(6)]
    for i, label in enumerate(labels):
        memory.append_checkpoint(
            ticket_id=ticket.external_id,
            workspace_slug="lg",
            run_id=f"run_{i}",
            entry=_protocol_entry(label),
        )

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory, max_chars=100_000)
    assert result.checkpoints_injected == 6
    for label in labels:
        assert label in result.text


def test_a_log_written_before_entries_were_delimited_still_reads(tmp_path):
    """The 815 logs already in the vault carry no delimiter.

    They are split on blank lines as before — imperfectly, which is what they
    were written as, and better than reading them as one blob or not at all.
    """
    memory = _memory(tmp_path)
    ticket = _ticket()
    log = tmp_path / "Loregarden" / "Checkpoints" / "lg" / "42-add-rate-limiting" / "run-old.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        '---\ntype: "checkpoint"\n---\n\n'
        "# Checkpoint log — 42-add-rate-limiting / run-old\n\n"
        "Chose a token bucket.\n\nChose a 60s window.\n\n",
        encoding="utf-8",
    )

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory)
    assert result.checkpoints_injected == 2
    assert "token bucket" in result.text
    assert "60s window" in result.text


def test_a_log_open_across_the_change_keeps_both_halves(tmp_path):
    """A run in flight when the delimiter landed has an undelimited prefix.

    That prefix is the earlier stages of the run being briefed — the most
    valuable part — so it is split the old way rather than dropped or returned
    as one blob with the delimited entries.
    """
    memory = _memory(tmp_path)
    ticket = _ticket()
    log = tmp_path / "Loregarden" / "Checkpoints" / "lg" / "42-add-rate-limiting" / "run-mixed.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        '---\ntype: "checkpoint"\n---\n\n'
        "# Checkpoint log — 42-add-rate-limiting / run-mixed\n\n"
        "Written before the delimiter.\n\n",
        encoding="utf-8",
    )
    memory.append_checkpoint(
        ticket_id=ticket.external_id,
        workspace_slug="lg",
        run_id="run-mixed",
        entry=_protocol_entry("written after"),
    )

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory)
    assert result.checkpoints_injected == 2
    assert "Written before the delimiter." in result.text
    assert "written after" in result.text


def test_checkpoints_under_two_slugs_order_by_recency_not_by_directory(tmp_path):
    """23 tickets in the live vault have logs under both an id and an external-id
    directory, from either side of the id restructure. The cap used to be filled
    from whichever directory the candidate *set* yielded first, so which run
    reached the prompt was set ordering — not recency, and not stable."""
    memory = _memory(tmp_path)
    ticket = _ticket()
    for i in range(_MAX_CHECKPOINTS):
        memory.append_checkpoint(
            ticket_id=ticket.id,
            workspace_slug="lg",
            run_id=f"old_run_{i}",
            entry=f"older decision {i}",
        )
    memory.append_checkpoint(
        ticket_id=ticket.external_id,
        workspace_slug="lg",
        run_id="new_run",
        entry="newest decision",
    )

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory, max_chars=100_000)
    assert result.text.index("newest decision") < result.text.index("older decision")


def test_each_checkpoint_renders_as_one_list_item(tmp_path):
    """Continuation lines are indented under the bullet.

    A multi-line entry with unindented continuations ends the markdown list, and
    its fields read as prose belonging to nothing.
    """
    memory = _memory(tmp_path)
    ticket = _ticket()
    memory.append_checkpoint(
        ticket_id=ticket.external_id,
        workspace_slug="lg",
        run_id="run_1",
        entry=_protocol_entry("token bucket"),
    )

    body = build_inherited_wisdom(ticket, ["lg"], memory=memory).text
    section = body.split("### Checkpoints from earlier stages\n", 1)[1]
    assert section.startswith("- ### [42-add-rate-limiting]")
    assert "\n  **Confidence:** high" in section
    assert section.count("\n- ") == 0


def test_the_default_char_cap_does_not_bind_on_a_saturated_briefing(tmp_path):
    """Six checkpoints and five learnings, each the size real ones run to.

    The entry counts are what bound this section; `MAX_WISDOM_CHARS` is a
    backstop behind them. At 3000 it was the binding constraint instead — it cut
    81 of the vault's 927 real briefings — so a saturated briefing of
    realistically sized entries must survive it intact.
    """
    memory = _memory(tmp_path)
    ticket = _ticket(title=_REALISTIC_TITLE, description=_MATCHING_BODY)
    for i in range(_MAX_CHECKPOINTS):
        memory.append_checkpoint(
            ticket_id=ticket.external_id,
            workspace_slug="lg",
            run_id=f"run_{i}",
            entry=f"### [42] Implement — decision {i}\n\n" + "x" * 800,
        )
    for i in range(_MAX_MEMORY_HITS + 2):
        memory.append_learning(
            ticket_id=f"other-{i}",
            workspace_slug="lg",
            content=f"{_MATCHING_BODY}\n\n" + "y" * 800,
            title=f"Throttled retry lesson {i}",
        )

    result = build_inherited_wisdom(ticket, ["lg"], memory=memory)
    assert result.checkpoints_injected == _MAX_CHECKPOINTS
    assert result.learnings_injected == _MAX_MEMORY_HITS
    assert not result.truncated, (
        f"{result.pre_truncation_chars} chars exceeded MAX_WISDOM_CHARS={MAX_WISDOM_CHARS}"
    )
    for i in range(_MAX_CHECKPOINTS):
        assert f"decision {i}" in result.text


# ---------------------------------------------------------------------------
# S1 — the grounding verdict in the briefing (lg-code-knowledge-368, R4).
#
# The lookup is INJECTED: this module imports no database module, and it must
# not learn about the symbol map either. Every test below supplies its own
# callable, which is also how a read path proves it never guesses a verdict.
# ---------------------------------------------------------------------------

_GROUNDED_WS = "lg"


def _claim(verdict, qualified_name, location="", reason=""):
    check = GroundingCheck(
        verdict=verdict, qualified_name=qualified_name, location=location, reason=reason
    )
    return ClaimGrounding(verdict=verdict, checks=(check,), reason=reason)


@pytest.fixture(name="two_claims")
def two_claims_fixture(tmp_path):
    """Two recalled learnings on one topic, so ordering between them is visible."""
    memory = AgentMemoryService(graph_sqlite_base=tmp_path / "memory.sqlite")
    ids = {}
    with frozen_clock("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"):
        for key, title in (("first", "Routing lesson one"), ("second", "Routing lesson two")):
            ids[key] = memory.upsert_memory(
                title=title,
                body="Rate limiting on the public API.",
                workspace_slug=_GROUNDED_WS,
            )["graph"]["id"]
    return memory, ids


def _briefing(memory, lookup):
    return build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory, grounding_lookup=lookup)


def test_a_changed_claim_is_labelled_and_sorted_after_an_undemoted_one(two_claims):
    """Criterion 4: CHANGED is demoted — labelled in the line and sorted after —
    and never hidden. A claim the code has moved on from is still history the
    agent should see, which is the soft-invalidation contract of ticket 182."""
    memory, ids = two_claims

    text = _briefing(
        memory,
        lambda claims: {ids["first"]: _claim(GroundingVerdict.CHANGED, "pkg.alpha.edited")},
    ).text

    assert "CHANGED pkg.alpha.edited" in text
    assert "Routing lesson one" in text, "demoted, not hidden"
    assert text.index("Routing lesson two") < text.index("Routing lesson one")


def test_a_missing_claim_is_demoted_the_same_way(two_claims):
    memory, ids = two_claims

    text = _briefing(
        memory,
        lambda claims: {ids["first"]: _claim(GroundingVerdict.MISSING, "pkg.alpha.renamed_away")},
    ).text

    assert "MISSING pkg.alpha.renamed_away" in text
    assert text.index("Routing lesson two") < text.index("Routing lesson one")


def test_a_moved_claim_is_labelled_with_its_new_file_and_line_and_does_not_reorder(two_claims):
    """UX S1's action: the next step is a file to open in this checkout rather
    than a search. MOVED does not reorder, because the claim is still true of
    the same code."""
    memory, ids = two_claims
    order = [
        row["title"]
        for row in memory.recall_related("rate limiting public", workspace_slugs=[_GROUNDED_WS])
    ]

    text = _briefing(
        memory,
        lambda claims: {
            ids["first"]: _claim(
                GroundingVerdict.MOVED, "pkg.alpha.moving_house", location="pkg/gamma.py:1"
            )
        },
    ).text

    assert "MOVED pkg.alpha.moving_house -> pkg/gamma.py:1" in text
    assert [title for title in order if title in text] == order


@pytest.mark.parametrize(
    "verdict",
    [GroundingVerdict.GROUNDED, GroundingVerdict.UNVERIFIABLE],
    ids=["grounded", "unverifiable"],
)
def test_grounded_and_unverifiable_render_nothing_at_all(two_claims, verdict):
    """UX S1. With 0 anchored claims live, an unconditional label would add the
    same string to all 5 lines of every prompt in the system and train every
    reader to skip the suffix that already carries supersession."""
    memory, ids = two_claims
    reason = "no symbol map for this checkout" if verdict is GroundingVerdict.UNVERIFIABLE else ""

    result = _briefing(
        memory,
        lambda claims: {ids["first"]: _claim(verdict, "pkg.alpha.steady", reason=reason)},
    )

    assert "pkg.alpha.steady" not in result.text
    assert verdict.value not in result.text.lower()


def test_a_briefing_with_no_anchored_claims_is_byte_identical_to_the_pre_change_output(two_claims):
    """UX S1's first byte-identity case. A lookup that returns no entry for any
    recalled claim — which is every claim today — must change nothing."""
    memory, _ids = two_claims

    with_lookup = _briefing(memory, lambda claims: {})
    without = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert with_lookup.text == without.text


def test_a_briefing_in_a_checkout_with_no_symbol_map_is_byte_identical(two_claims):
    """UX S1's second case, and D4's fail-safe direction. Until 284 builds a map
    in production every verdict is UNVERIFIABLE, so this is what every real run
    reads — unchanged, rather than a briefing with every claim demoted."""
    memory, ids = two_claims
    unverifiable = {
        node_id: _claim(
            GroundingVerdict.UNVERIFIABLE,
            "pkg.alpha.steady",
            reason="no symbol map for this checkout",
        )
        for node_id in ids.values()
    }

    with_lookup = _briefing(memory, lambda claims: unverifiable)
    without = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert with_lookup.text == without.text


def test_a_raising_lookup_leaves_every_line_as_it_reads_today_and_logs_once(two_claims, caplog):
    """UX S1's error state. A never-raising guard mirroring `_confidences`: one
    warning, a flag on the result, and every line exactly as it reads today. It
    never shortens the briefing and never guesses a verdict."""
    memory, _ids = two_claims

    def broken(_claims):
        raise RuntimeError("symbol map gone")

    with caplog.at_level(logging.WARNING, logger="loregarden.agents.inherited_wisdom"):
        result = _briefing(memory, broken)
    unchanged = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert result.grounding_unavailable is True
    assert result.text == unchanged.text
    assert result.learnings_injected == unchanged.learnings_injected
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_the_grounding_note_sits_between_supersession_and_confidence(two_claims):
    """UX S1: same slot, same grammar as `superseded by`, and before the
    confidence note. One `_( … )` suffix whose order is stable is what keeps a
    reader able to skim it."""
    memory, ids = two_claims
    memory.create_relation(
        source_id=ids["second"],
        target_id=ids["first"],
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=_GROUNDED_WS,
    )

    text = _briefing(
        memory,
        lambda claims: {ids["first"]: _claim(GroundingVerdict.CHANGED, "pkg.alpha.edited")},
    ).text

    # The claim's OWN bullet, not the 1-hop digest line that merely names it:
    # `  - ← _supersedes_: Routing lesson one` matches the title too and
    # carries no note suffix at all.
    line = next(line for line in text.splitlines() if line.startswith("- **Routing lesson one**"))
    assert line.index("superseded by") < line.index("CHANGED pkg.alpha.edited")


def test_a_demoted_claim_sorts_after_a_superseded_one(two_claims):
    """Criterion 4's exact words: demoted claims sort AFTER superseded ones.
    `superseded` is a human-visible history; a CHANGED verdict is the machine
    saying the code moved on, which is the weaker claim of the two."""
    memory, ids = two_claims
    memory.create_relation(
        source_id=ids["first"],
        target_id=ids["second"],
        relation_type=MemoryRelationType.SUPERSEDES,
        workspace_slug=_GROUNDED_WS,
    )

    text = _briefing(
        memory,
        lambda claims: {ids["first"]: _claim(GroundingVerdict.CHANGED, "pkg.alpha.edited")},
    ).text

    assert text.index("Routing lesson two") < text.index("Routing lesson one")


def test_the_lookup_is_asked_for_every_recalled_claim_and_nothing_else(two_claims):
    """The seam's shape: `(claim_id, anchors_json)` pairs, one per recalled
    learning. A lookup handed a node id it cannot key on silently returns
    nothing, which reads exactly like a corpus with no anchors in it."""
    memory, ids = two_claims
    seen = []

    def record(claims):
        seen.append(list(claims))
        return {}

    _briefing(memory, record)

    assert len(seen) == 1
    assert {claim_id for claim_id, _anchors in seen[0]} == set(ids.values())


# ---------------------------------------------------------------------------
# Criterion 4 — the agent-facing reader census, derived from the capability.
# ---------------------------------------------------------------------------

#: The two seams that put durable memory in front of an agent. Not a list
#: somebody maintains: `test_the_agent_facing_reader_census_is_derived` finds
#: them by what they CALL, so a third one added later reds a test instead of
#: passing review.
_AGENT_FACING_READS = ("recall_related(", "memory.search(")
_EXPECTED_READERS = {"inherited_wisdom.py", "memory_tools.py"}


def _agent_facing_modules() -> dict[str, Path]:
    package = Path(loregarden.__file__).parent
    roots = (package / "agents", package / "mcp")
    found: dict[str, Path] = {}
    for root in roots:
        for path in root.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            if any(call in source for call in _AGENT_FACING_READS):
                found[path.name] = path
    return found


def test_the_agent_facing_reader_census_is_derived_from_the_capability():
    """Criterion 4: BOTH agent-facing read paths carry the verdict, and a third
    reader added later reds a test rather than shipping an unverified claim
    into a prompt. The census is computed from the calls, not maintained."""
    readers = _agent_facing_modules()

    assert set(readers) == _EXPECTED_READERS
    for name, path in readers.items():
        source = path.read_text(encoding="utf-8")
        assert "grounding" in source, f"{name} reads memory for an agent without a verdict"


# ---------------------------------------------------------------------------
# S1 under an injected lookup that misbehaves (test-break).
#
# The lookup is supplied by the caller, so its shape is not something this
# module can prove at import time — only the guard around it can. The designed
# suite pins the lookup that RAISES; these pin the ones that return the wrong
# thing, answer about the wrong claim, or answer about nothing at all, which
# are the three ways a callable fails without raising.
# ---------------------------------------------------------------------------


def test_the_grounding_flag_is_false_when_the_lookup_answers(two_claims):
    """`grounding_unavailable` is the honest half of this surface, and a flag
    that is never False carries no information. Pinned beside the raising case
    so "the guard fired" and "the guard is always on" cannot look the same."""
    memory, ids = two_claims

    answered = _briefing(
        memory, lambda claims: {ids["first"]: _claim(GroundingVerdict.CHANGED, "pkg.alpha.edited")}
    )
    silent = _briefing(memory, lambda claims: {})

    assert answered.grounding_unavailable is False
    assert silent.grounding_unavailable is False


def test_no_lookup_at_all_is_not_an_unavailable_lookup(two_claims):
    """`grounding_lookup=None` is every caller that has not been wired yet —
    the API, the tests, every non-CLI entry point. None of them is a failure,
    and a run that reports one teaches an operator to ignore the flag."""
    memory, _ids = two_claims

    result = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert result.grounding_unavailable is False


@pytest.mark.parametrize(
    "answer", [None, "grounded", [("id", "verdict")]], ids=["none", "str", "list"]
)
def test_a_lookup_that_returns_the_wrong_type_is_guarded_like_one_that_raises(
    two_claims, caplog, answer
):
    """A callable injected across a seam fails by returning nonsense at least as
    often as by raising — a partial refactor, a stub, an adapter that forgot to
    return. The guard must cover both, or the first one of these assembles no
    prompt at all on the path that assembles every non-verify prompt.
    """
    memory, _ids = two_claims

    with caplog.at_level(logging.WARNING, logger="loregarden.agents.inherited_wisdom"):
        result = _briefing(memory, lambda claims: answer)
    unchanged = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert result.text == unchanged.text
    assert result.learnings_injected == unchanged.learnings_injected


def test_a_verdict_about_a_claim_that_was_not_recalled_changes_nothing(two_claims):
    """The lookup is keyed by node id and the briefing holds five of 614 nodes,
    so a reply about a claim this briefing never recalled is the normal case of
    a stale or over-eager cache. It must not append a line nobody asked for."""
    memory, _ids = two_claims

    result = _briefing(
        memory,
        lambda claims: {
            "a-node-id-not-in-this-briefing": _claim(
                GroundingVerdict.MISSING, "pkg.alpha.renamed_away"
            )
        },
    )
    unchanged = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert result.text == unchanged.text


def test_a_demoted_line_names_the_anchor_that_was_demoted(two_claims):
    """UX S1's stated floor: the line names the anchor's qualified name so the
    next step is a file to open. A claim with two anchors, one fine and one
    not, must name the one that is NOT fine — naming the healthy sibling is a
    verdict word pointing at the wrong symbol, which is worse than none."""
    memory, ids = two_claims
    mixed = ClaimGrounding(
        verdict=GroundingVerdict.CHANGED,
        checks=(
            GroundingCheck(
                verdict=GroundingVerdict.GROUNDED,
                qualified_name="pkg.alpha.steady",
                location="pkg/alpha.py:1",
                reason="",
            ),
            GroundingCheck(
                verdict=GroundingVerdict.CHANGED,
                qualified_name="pkg.alpha.edited",
                location="",
                reason="",
            ),
        ),
        reason="",
    )

    text = _briefing(memory, lambda claims: {ids["first"]: mixed}).text

    assert "CHANGED pkg.alpha.edited" in text
    assert "pkg.alpha.steady" not in text


def test_a_claim_grounding_carrying_no_checks_does_not_break_the_line(two_claims):
    """A verdict with an empty `checks` tuple has no symbol to name. It is not
    a shape `claim_verdicts` produces, which is exactly why it is worth one
    test: the renderer reaching for `checks[0]` turns a future caller's empty
    tuple into an IndexError inside every prompt this system assembles."""
    memory, ids = two_claims
    empty = ClaimGrounding(verdict=GroundingVerdict.CHANGED, checks=(), reason="")

    result = _briefing(memory, lambda claims: {ids["first"]: empty})

    assert "Routing lesson one" in result.text


def test_every_claim_demoted_still_briefs_every_claim(two_claims):
    """Criterion 4's "never hidden", at the volume where hiding is tempting: a
    checkout where every anchored claim has drifted. Demotion is a sort key,
    not a filter, so the briefing is the same length — a shorter one is the
    soft-invalidation contract of ticket 182 turned back into deletion."""
    memory, ids = two_claims
    all_changed = {
        node_id: _claim(GroundingVerdict.CHANGED, "pkg.alpha.edited") for node_id in ids.values()
    }

    result = _briefing(memory, lambda claims: all_changed)
    unchanged = build_inherited_wisdom(_ticket(), [_GROUNDED_WS], memory=memory)

    assert result.learnings_injected == unchanged.learnings_injected
    assert "Routing lesson one" in result.text
    assert "Routing lesson two" in result.text
