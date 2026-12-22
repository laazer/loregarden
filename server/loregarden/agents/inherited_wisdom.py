"""Prior decisions and learnings for a ticket, injected into the stage prompt.

Continuity was pull-only: a stage prompt carried `ticket.blocking_issues` and
nothing else, so checkpoints and learnings recorded by earlier stages stayed
invisible unless an agent thought to go looking for them. Agents that did not
ask re-derived decisions their predecessors had already made.

The briefing degrades rather than failing — memory is optional infrastructure
on synced network storage — but it now *reports* the degradation instead of
returning a bare "" that reads exactly like "no memory exists yet". It reports
what the stores WERE (read / unconfigured / errored / not queried), never what
its row counts imply.

This module deliberately imports no database module: the briefing is assembled
before anything is persisted, and its telemetry row is written by
`services.memory_briefing_telemetry` from the record returned here.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any

from loregarden.models.domain import Ticket
from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState
from loregarden.models.domain.memory_enums import MemoryRelationType, RelationDirection
from loregarden.models.domain.symbol_map_claims import ClaimGrounding
from loregarden.models.domain.symbol_map_enums import GroundingVerdict
from loregarden.services import term_overlap
from loregarden.services.checkpoint_logs import ticket_checkpoint_logs
from loregarden.services.learning_confidence import UNOBSERVED, LearningConfidence, describe
from loregarden.services.memory_agent_search import search_scope
from loregarden.services.memory_claim_scope import foreign_claim_grounding
from loregarden.services.memory_errors import MemoryStoreReadError
from loregarden.services.memory_scope import scope_readiness
from loregarden.services.memory_service import AgentMemoryService

logger = logging.getLogger(__name__)

#: A backstop against one pathological entry, not the budget that decides how
#: much history a stage inherits. `_MAX_CHECKPOINTS` and `_MAX_MEMORY_HITS` do
#: that, and 11 entries is what bounds the section's size.
#:
#: It was 3000, which was the binding constraint instead. Built against every
#: one of the 927 real briefings the vault can currently assemble, with nothing
#: truncated: median 1643 chars, p90 2723, p99 5771, longest 9678. At 3000 the
#: cap cut 81 of them and dropped 128,591 characters of recorded decisions on
#: the floor; nothing at all truncates above 12,000. 16,000 leaves room for the
#: entries to grow — and for the real learnings that currently lose recall slots
#: to test residue, which are longer than the residue they will replace.
#:
#: Truncation is still reported (`truncated`, `pre_truncation_chars`), so the day
#: this binds again it says so rather than silently shortening the briefing.
#:
#: It binds again: since 2026-10-24, 560 of 1668 built briefings overran it (mean
#: 26k before the cut, longest 46k). Six checkpoints at a few thousand characters
#: each fill it alone, and cutting the tail took every learning out of 474 of them.
#: `LEARNINGS_SHARE` is why that cannot happen: checkpoints are what gets cut.
MAX_WISDOM_CHARS = 16000
#: Learnings are guaranteed 1/Nth of the cap however long the checkpoints run, and
#: take whatever the checkpoints leave beyond that. Live learnings run long (the
#: graph's longest title is 1,841 characters), so five can overrun a quarter of the
#: cap; the long ones are then shortened rather than any being dropped.
LEARNINGS_SHARE = 4
#: A learning shortened below this says too little; the lowest-ranked go instead.
MIN_LEARNING_CHARS = 200
#: Ends a checkpoint section that was cut, so the agent knows there is more.
CUT_MARKER = "\n_(checkpoints cut to fit; read the rest with `loregarden_search_memory`)_"
_MAX_CHECKPOINTS = 6
_MAX_MEMORY_HITS = 5
#: The 1-hop digest's hard caps (179). Per surfaced learning, then per briefing:
#: a densely connected node gets its best few neighbours and no more, and the
#: whole digest cannot outgrow a couple of learnings' worth of text however
#: many edges exist.
MAX_RELATED_PER_LEARNING = 3
MAX_RELATED_CHARS = 1200
_MAX_RELATED_TITLE = 120

#: The stores `store_readiness` reports on — every kind except the factory.
_READY_STORES = (MemoryStoreKind.CHECKPOINTS, MemoryStoreKind.VAULT, MemoryStoreKind.GRAPH)
#: Confidence for a set of graph node ids (178). Supplied by the caller, which
#: owns the database session this module deliberately never imports.
ConfidenceLookup = Callable[[Sequence[str]], Mapping[str, LearningConfidence]]
#: Grounding verdicts for `(claim_id, anchors_json)` pairs (368). Supplied by
#: the caller for the same reason confidence is: the verdict needs the control
#: plane's session and this module never opens one.
GroundingLookup = Callable[[Sequence[tuple[str, str]]], Mapping[str, "ClaimGrounding"]]

#: The verdicts that demote a claim: the code it describes has moved on, so it
#: sorts after a superseded one. MOVED does not reorder — the claim is still
#: true of the same code, which merely lives somewhere else now.
_DEMOTING = frozenset({GroundingVerdict.CHANGED, GroundingVerdict.MISSING})
#: The verdicts that render NOTHING. With 0 anchored claims live, an
#: unconditional label would add the same string to all five lines of every
#: prompt in the system and train every reader to skip the suffix that already
#: carries supersession.
_SILENT = frozenset({GroundingVerdict.GROUNDED, GroundingVerdict.UNVERIFIABLE})

#: Durable recall consults GRAPH only (Cutover R5/R8). Checkpoints still read
#: the vault separately; VAULT is not a durable-memory recall store.
_RECALL_STORES = (MemoryStoreKind.GRAPH,)


@dataclass(frozen=True, slots=True)
class InheritedWisdom:
    """The briefing, and the facts about how it was assembled.

    `store_states` is the honest half: it says what each store was, so an
    unopenable graph and an empty one cannot report the same thing. Row counts
    are a measurement, not a diagnosis — nothing downstream may infer
    error-versus-empty from them.

    `checkpoints_injected` and `learnings_injected` count what is in `text`, not
    what recall found; a checkpoint cut partway still counts. The `_saturated`
    pair is the other half: whether recall hit its cap.
    """

    text: str
    checkpoints_injected: int = 0
    learnings_injected: int = 0
    checkpoints_saturated: bool = False
    learnings_saturated: bool = False
    query_had_terms: bool = False
    chars_injected: int = 0
    pre_truncation_chars: int = 0
    truncated: bool = False
    store_states: Mapping[MemoryStoreKind, MemoryStoreState] = field(default_factory=dict)
    store_errors: tuple[str, ...] = ()
    elapsed_ms: int = 0
    #: Graph node ids of the learnings that reached `text`, in briefing order.
    #: What `record_briefing` links to the run (178). Only learnings whose line
    #: survived truncation: one cut off the prompt was not surfaced.
    learning_node_ids: tuple[str, ...] = ()
    related_injected: int = 0
    #: True when a confidence lookup was supplied and failed, so the learnings
    #: went out unranked and unannotated rather than silently looking unrated.
    confidence_unavailable: bool = False
    #: True when a grounding lookup was supplied and failed (368). The briefing
    #: then reads exactly as it does today — never shorter, never with a
    #: guessed verdict — and says here that no verdict was available.
    grounding_unavailable: bool = False

    @classmethod
    def not_attempted(cls) -> InheritedWisdom:
        """The one value recorded when no briefing was assembled at all.

        Its `store_states` is empty because no store was consulted — not
        because three stores read as nothing.
        """
        return cls(text="")


@dataclass(frozen=True, slots=True)
class _Lookup:
    """One store read, and the label for the store if it failed. Module-private."""

    entries: list[Any]
    store: MemoryStoreKind | None = None
    error: str = ""


def _checkpoint_entries(
    memory: AgentMemoryService, ticket: Ticket, workspace_slugs: list[str]
) -> list[str]:
    """Most recent checkpoint entries for this ticket, newest run first.

    Single-workspace by `memory_authority`, which is why this takes the scope
    and reads only its first slug: checkpoints are a VAULT kind, and a sibling
    workspace's per-run assumption log is not the durable shared knowledge the
    graph fan-out carries. Widening it would also scan every sibling's notes
    off synced storage on every prompt build.
    """
    store = memory.obsidian
    if not store:
        return []
    entries: list[str] = []
    for log in ticket_checkpoint_logs(store, ticket, workspace_slugs[0]):
        entries.extend(log.entries)
        if len(entries) >= _MAX_CHECKPOINTS:
            break
    return entries[:_MAX_CHECKPOINTS]


def _recall_query(ticket: Ticket) -> str:
    """The exact text `_memory_hits` searches on.

    Title *and* description: a title alone is a handful of terms, several of
    them stopwords, and the description is where a ticket says what it is
    actually about.
    """
    return " ".join(part for part in (ticket.title, ticket.description) if part).strip()


def _memory_hits(
    memory: AgentMemoryService, ticket: Ticket, workspace_slugs: list[str]
) -> list[dict[str, Any]]:
    """Graph learnings and memory notes whose text overlaps this ticket, best first.

    `_MAX_MEMORY_HITS` is the budget for the WHOLE scope, not per slug: the
    cap applies to the merged, ranked set inside `recall_related`, so the
    order of the slug list never decides which lessons an agent reads.
    """
    query = _recall_query(ticket)
    if not query:
        return []
    found = memory.recall_related(query, workspace_slugs=workspace_slugs, limit=_MAX_MEMORY_HITS)
    return [row for row in found if str(row.get("title") or "").strip()][:_MAX_MEMORY_HITS]


def rank_learnings(
    rows: list[dict[str, Any]],
    confidence: Mapping[str, LearningConfidence],
    grounding: Mapping[str, ClaimGrounding] | None = None,
) -> list[dict[str, Any]]:
    """Order recalled learnings by the lower bound of their confidence (178).

    Demoted learnings go last, then superseded ones. Demotion is CHANGED or
    MISSING (368): `superseded` is a human-visible history, while a CHANGED
    verdict is the machine saying the code moved on, which is the weaker claim
    of the two. Demotion is a sort key and never a filter — a claim the code
    has moved on from is still history the agent should see, which is the
    soft-invalidation contract of ticket 182.

    Stable, so learnings with equal bounds — every unobserved one — keep their
    relevance order. The lower bound rather than the mean is what makes this
    sample-size aware: one lucky clean pass does not outrank a long record.
    """
    verdicts = grounding or {}
    return sorted(
        rows,
        key=lambda row: (
            _verdict_of(verdicts.get(row["id"])) in _DEMOTING,
            bool(row.get("superseded_by")),
            -confidence.get(row["id"], UNOBSERVED).lower_bound,
        ),
    )


def _verdict_of(claim: ClaimGrounding | None) -> GroundingVerdict | None:
    return claim.verdict if claim is not None else None


def _grounding_note(claim: ClaimGrounding | None) -> str:
    """The one phrase a demoted or moved claim adds to the line's note suffix.

    GROUNDED and UNVERIFIABLE render nothing at all. The others name the
    ANCHOR that was demoted, not a healthy sibling of it: a verdict word
    pointing at the wrong symbol is worse than none, and UX S1's floor is that
    the next step is a file to open rather than a search.
    """
    verdict = _verdict_of(claim)
    if verdict is None or verdict in _SILENT:
        return ""
    # `checks` is empty only for a caller this module does not produce; a
    # renderer reaching for `checks[0]` would turn that into an IndexError
    # inside every prompt this system assembles.
    named = next((check for check in claim.checks if check.verdict is verdict), None)
    if named is None:
        return ""
    label = f"{verdict.value.upper()} {named.qualified_name}"
    return f"{label} -> {named.location}" if named.location else label


def rank_related(
    rows: list[dict[str, Any]], confidence: Mapping[str, LearningConfidence]
) -> list[dict[str, Any]]:
    """THE ranking swap point for the 1-hop digest (179).

    Edges whose type is the point come first — a contradiction or a
    supersession is what an agent must not miss, and a capped digest that
    dropped one for a plain mention would hide exactly that. Then confidence
    lower bound, then recency. Change how neighbours are chosen here and
    nowhere else.
    """
    by_recency = sorted(rows, key=lambda row: row.get("updated_at") or "", reverse=True)
    return sorted(
        by_recency,
        key=lambda row: (
            row["relation_type"] not in _STRUCTURAL_EDGES,
            -confidence.get(row["node_id"], UNOBSERVED).lower_bound,
        ),
    )


def _learning_line(
    row: dict[str, Any],
    confidence: LearningConfidence | None,
    grounding: ClaimGrounding | None = None,
    own_workspace_slug: str = "",
) -> str:
    """One recalled claim, and the notes that qualify it.

    The note suffix reads the workspace label, then supersession, then
    grounding, then confidence — same slot, same grammar, stable order, which
    is what keeps a reader able to skim it.

    The label comes FIRST because it scopes everything after it: the title,
    the summary and the successor's title are all claims about another
    repository, and a reader who meets the scope after the claim has already
    read the claim as their own. It is added UNCONDITIONALLY rather than only
    when other notes exist: on the common foreign row confidence is absent and
    the UNVERIFIABLE grounding verdict renders nothing (`_SILENT`), so a label
    appended to a non-empty list vanishes on exactly the row that needs it.
    A row from the reader's own workspace carries no label — six identical
    words on every line of every single-workspace prompt would train the
    reader to skip the slot.
    """
    title = str(row.get("title") or "").strip()
    summary = " ".join(str(row.get("body") or "").split())[:240]
    line = f"- **{title}** — {summary}" if summary else f"- **{title}**"
    notes = [describe(confidence)] if confidence is not None else []
    verdict = _grounding_note(grounding)
    if verdict:
        notes.insert(0, verdict)
    successors = row.get("superseded_by") or []
    if successors:
        # History, not an error: the agent should know it is no longer current
        # and what replaced it, rather than acting on it as settled.
        notes.insert(0, "superseded by " + "; ".join(s["title"] for s in successors))
    home = str(row.get("workspace_slug") or "")
    if home and home != own_workspace_slug:
        notes.insert(0, f"from workspace {home}")
    return f"{line} _({'; '.join(notes)})_" if notes else line


_ARROWS = {RelationDirection.OUT: "→", RelationDirection.IN: "←"}
#: Edge types ranked ahead of everything else in the digest (see `rank_related`).
_STRUCTURAL_EDGES = frozenset(
    {MemoryRelationType.CONTRADICTS.value, MemoryRelationType.SUPERSEDES.value}
)


def _related_lines(
    anchors: list[str],
    related: list[dict[str, Any]],
    confidence: Mapping[str, LearningConfidence],
) -> dict[str, list[str]]:
    """The digest lines for each surfaced learning, under both caps."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in related:
        if row["node_id"] != row["anchor_id"]:
            grouped.setdefault(row["anchor_id"], []).append(row)
    lines: dict[str, list[str]] = {}
    budget = MAX_RELATED_CHARS
    for anchor in anchors:
        for row in rank_related(grouped.get(anchor, []), confidence)[:MAX_RELATED_PER_LEARNING]:
            title = " ".join(str(row["title"]).split())[:_MAX_RELATED_TITLE]
            flag = "⚠ " if row["relation_type"] == MemoryRelationType.CONTRADICTS else ""
            line = f"  - {flag}{_ARROWS[row['direction']]} _{row['relation_type']}_: {title}"
            if len(line) + 1 > budget:
                return lines
            budget -= len(line) + 1
            lines.setdefault(anchor, []).append(line)
    return lines


def _related_digest(
    memory: AgentMemoryService, hits: list[dict[str, Any]], _scope: list[str]
) -> list[dict[str, Any]]:
    """The 1-hop digest rows for these hits, read in each hit's OWN graph.

    `related_digest_rows` keeps its single-slug signature and the caller loops
    it, because cross-workspace `memory_relations` edges do not exist: an edge
    lives in the same graph file as the node it hangs off. One call with
    merged ids against one graph therefore renders no digest at all under a
    foreign learning, which reads exactly like "this lesson stands alone".

    Only graphs the hits already came out of are opened, so this creates no
    file either. The digest lines carry no workspace label of their own — the
    parent learning's covers them, and repeating it per line would spend
    `MAX_RELATED_CHARS` on repetition.
    """
    rows: list[dict[str, Any]] = []
    by_slug: dict[str, list[str]] = {}
    for hit in hits:
        by_slug.setdefault(str(hit.get("workspace_slug") or ""), []).append(hit["id"])
    for slug, node_ids in by_slug.items():
        rows += memory.related_digest_rows(node_ids, workspace_slug=slug)
    return rows


def _safely(
    fetch,
    store: AgentMemoryService,
    ticket: Ticket,
    workspace_slugs: list[str],
    *,
    label: str,
    default_store: MemoryStoreKind,
) -> _Lookup:
    """Run one lookup, degrading to nothing rather than taking the section down.

    Memory is optional infrastructure on synced network storage, and its graph
    lives in a per-workspace SQLite file that may not exist yet. The failure is
    still *named*: a labelled `MemoryStoreReadError` carries the store that
    actually failed, and anything else is attributed to the store this lookup
    was reading.
    """
    try:
        return _Lookup(entries=fetch(store, ticket, workspace_slugs))
    except MemoryStoreReadError as exc:
        logger.warning(
            "Inherited wisdom: %s unavailable for ticket %s", label, ticket.id, exc_info=True
        )
        return _Lookup(entries=[], store=exc.store, error=type(exc.__cause__).__name__)
    except Exception as exc:  # noqa: BLE001 - optional infrastructure, never fatal
        logger.warning(
            "Inherited wisdom: %s unavailable for ticket %s", label, ticket.id, exc_info=True
        )
        return _Lookup(entries=[], store=default_store, error=type(exc).__name__)


def _elapsed_ms(started: float) -> int:
    return int(round((perf_counter() - started) * 1000))


def build_inherited_wisdom(
    ticket: Ticket,
    workspace_slugs: list[str],
    *,
    memory: AgentMemoryService | None = None,
    max_chars: int = MAX_WISDOM_CHARS,
    confidence_lookup: ConfidenceLookup | None = None,
    grounding_lookup: GroundingLookup | None = None,
) -> InheritedWisdom:
    """Checkpoints and learnings this ticket already carries, plus how it went.

    `workspace_slugs` is the SCOPE the GRAPH leg reads, the CHECKOUT's own
    workspace first (lg-carry-product-3288). The caller derives it from the
    run's ticket; a stage agent reading its own prompt never calls a tool, so
    this is the only way an initiative's shared lessons reach it. The vault
    leg and `ticket_checkpoint_logs` stay single-workspace: `memory_authority`
    settles that the vault carries only `blog_post | checkpoint`, which is not
    the durable shared knowledge the fan-out is about, and widening it would
    scan every sibling's notes off synced storage on every prompt build.

    Never raises ON A STORE FAILURE. The vault is optional and lives on synced
    network storage, so an unconfigured, stalled, or unreadable store must
    degrade to a prompt without this section rather than failing the run — but
    the returned record says which of those three happened. An EMPTY scope is
    not a store failure, it is a caller bug, and degrading quietly there reads
    the shared multi-tenant base graph file — every tenant's rows at once, in
    one agent's prompt. It is refused, at the boundary, before any store is
    touched.
    """
    started = perf_counter()
    # Before the service is even built: a scope this wrong cannot be degraded
    # into, and the refusal must not depend on whether memory is configured.
    scope = search_scope(workspace_slugs)
    own = scope[0]
    try:
        store = memory or AgentMemoryService.from_settings()
    except Exception as exc:  # noqa: BLE001 - optional infrastructure, never fatal
        logger.warning("Inherited wisdom unavailable for ticket %s", ticket.id, exc_info=True)
        # No service means no store was reached, which is a failure and not an
        # absence: a box whose vault env var is unset used to report zero errors
        # forever, which is this ticket's own opening scenario.
        return InheritedWisdom(
            text="",
            store_states=dict.fromkeys(_READY_STORES, MemoryStoreState.ERRORED),
            store_errors=(f"{MemoryStoreKind.SERVICE.value}:{type(exc).__name__}",),
            elapsed_ms=_elapsed_ms(started),
        )

    # Sampled BEFORE the lookups: `_memory_hits` constructs the graph store,
    # which creates the very file readiness is asking about. Per slug, because
    # a single sample reused across the scope both mis-reports a sibling and
    # lets the fan-out mkdir a `memory.db` in every workspace that has none;
    # `recall_related` samples again for the slug it is about to open, which is
    # the sample that gates it. The vault legs do not vary by slug, so the
    # union reports them as the caller's own workspace alone does.
    states = scope_readiness(store.store_readiness(workspace_slug=slug) for slug in scope)
    query_had_terms = bool(term_overlap.terms(_recall_query(ticket)))
    if not query_had_terms:
        # `recall_related` returns before touching either store, so a store that
        # was configured and never opened is neither read nor absent.
        for kind in _RECALL_STORES:
            if states.get(kind) == MemoryStoreState.READ:
                states[kind] = MemoryStoreState.NOT_QUERIED

    # Guarded separately. The two come from different stores — checkpoints from
    # vault files, hits from a per-workspace SQLite graph — and sharing one guard
    # meant an unopenable graph silently took the checkpoints down with it.
    checkpoints = _safely(
        _checkpoint_entries,
        store,
        ticket,
        scope,
        label="checkpoints",
        default_store=MemoryStoreKind.CHECKPOINTS,
    )
    hits = _safely(
        _memory_hits,
        store,
        ticket,
        scope,
        label="learnings",
        default_store=MemoryStoreKind.GRAPH,
    )

    anchors = [row["id"] for row in hits.entries]
    related = (
        _safely(
            lambda m, _t, scope_: _related_digest(m, hits.entries, scope_),
            store,
            ticket,
            scope,
            label="related learnings",
            default_store=MemoryStoreKind.GRAPH,
        )
        if anchors
        else _Lookup(entries=[])
    )

    errors: list[str] = []
    for lookup in (checkpoints, hits, related):
        if lookup.store is None:
            continue
        states[lookup.store] = MemoryStoreState.ERRORED
        errors.append(f"{lookup.store.value}:{lookup.error}")

    confidence, confidence_unavailable = _confidences(
        confidence_lookup, [*anchors, *(row["node_id"] for row in related.entries)], ticket
    )
    grounding, grounding_unavailable = _groundings(grounding_lookup, hits.entries, ticket, own)
    ranked = rank_learnings(hits.entries, confidence, grounding)
    digest = _related_lines([row["id"] for row in ranked], related.entries, confidence)
    annotate = confidence_lookup is not None and not confidence_unavailable
    learning_lines = [
        _learning_line(
            row,
            confidence.get(row["id"], UNOBSERVED) if annotate else None,
            grounding.get(row["id"]),
            own,
        )
        for row in ranked
    ]
    learning_blocks = [
        "\n".join([line, *digest.get(row["id"], [])])
        for line, row in zip(learning_lines, ranked, strict=True)
    ]

    section = _assemble(checkpoints.entries, learning_blocks, max_chars)
    surfaced = [row["id"] for row in ranked[: section.learnings]]
    return InheritedWisdom(
        text=section.text,
        checkpoints_injected=section.checkpoints,
        learnings_injected=len(surfaced),
        checkpoints_saturated=len(checkpoints.entries) == _MAX_CHECKPOINTS,
        learnings_saturated=len(hits.entries) == _MAX_MEMORY_HITS,
        query_had_terms=query_had_terms,
        chars_injected=len(section.text),
        pre_truncation_chars=section.full_chars,
        # Measured against the pre-truncation length. `len(text) == max_chars`
        # would report every briefing that happens to land on the bound as
        # truncated, and the flag would stop meaning "context was lost".
        truncated=section.full_chars > max_chars,
        store_states=states,
        store_errors=tuple(sorted(errors)),
        elapsed_ms=_elapsed_ms(started),
        learning_node_ids=tuple(surfaced),
        related_injected=sum(len(digest.get(node_id, [])) for node_id in surfaced),
        confidence_unavailable=confidence_unavailable,
        grounding_unavailable=grounding_unavailable,
    )


def _confidences(
    lookup: ConfidenceLookup | None, node_ids: list[str], ticket: Ticket
) -> tuple[Mapping[str, LearningConfidence], bool]:
    """Confidence for these nodes, and whether the lookup failed.

    A failed lookup degrades to an unranked, unannotated section — the
    briefing is never-fatal — and says so on the result and in the log, so it
    cannot pass for a corpus in which nothing has been observed yet.
    """
    if lookup is None or not node_ids:
        return {}, False
    try:
        return lookup(node_ids), False
    except Exception:  # noqa: BLE001 - optional signal; reported on the result and logged
        logger.warning(
            "Inherited wisdom: confidence unavailable for ticket %s", ticket.id, exc_info=True
        )
        return {}, True


def _groundings(
    lookup: GroundingLookup | None,
    hits: list[dict[str, Any]],
    ticket: Ticket,
    own_workspace_slug: str,
) -> tuple[Mapping[str, ClaimGrounding], bool]:
    """Verdicts for these recalled claims, and whether the lookup failed.

    A never-raising guard mirroring `_confidences`: one warning, a flag on the
    result, and every line exactly as it reads today. It never shortens the
    briefing, never drops a claim and never substitutes a guessed verdict.

    The failure it guards is not only a raise. A callable injected across a
    seam returns nonsense at least as often — a partial refactor, a stub, an
    adapter that forgot to return — and the first of those would otherwise
    assemble no prompt at all on the path that assembles every non-verify
    prompt in the system.

    `grounding_lookup=None` is NOT a failure: it is every caller not yet
    wired, and a flag that is never False carries no information.

    **Hits are partitioned by the workspace they came out of, against the
    workspace of this CHECKOUT.** The lookup bound at `executors/cli.py`
    resolves every anchor against one checkout's symbol-map partition and
    receives `(claim_id, anchors_json)` with no provenance at all, so the
    partition cannot live inside it and cannot live in the `partial` either —
    it goes here, the only place that knows where a hit came from. Handed a
    foreign anchor, that lookup answers `MISSING`: the worst-severity verdict
    there is, asserting a deletion nobody observed about code that simply
    lives in another repository, and one that demotes the row as well. So a
    hit from outside this checkout's workspace is UNVERIFIABLE with a reason
    naming the workspace the claim belongs to, in the one spelling
    `memory_claim_scope` holds for both recall paths, and a hit from this
    checkout's own workspace is graded exactly as it was.

    An UNANCHORED claim still gets NO ENTRY, foreign or not: "no entry" is
    reserved for a claim that was never anchored, and a blanket UNVERIFIABLE
    for every foreign row erases that distinction.
    """
    if lookup is None or not hits:
        return {}, False
    # Only an ANCHORED foreign row is partitioned out. An unanchored one is
    # handed over exactly as it was and gets no entry from the lookup, which
    # is the distinction the briefing must not lose.
    foreign = {
        row["id"]: str(row.get("workspace_slug") or "")
        for row in hits
        if _anchors_json(row) and str(row.get("workspace_slug") or "") != own_workspace_slug
    }
    unverifiable = {node_id: foreign_claim_grounding(slug) for node_id, slug in foreign.items()}
    gradable = [(row["id"], _anchors_json(row)) for row in hits if row["id"] not in foreign]
    if not gradable:
        return unverifiable, False
    try:
        verdicts = dict(lookup(gradable).items())
        # Read the two attributes the renderer needs while still INSIDE the
        # guard. A Mapping of the wrong values would otherwise sail through
        # here and raise in `_learning_line`, where nothing catches it.
        for claim in verdicts.values():
            _ = (claim.verdict, claim.checks)
        return {**unverifiable, **verdicts}, False
    except Exception:  # noqa: BLE001 - optional signal; reported on the result and logged
        logger.warning(
            "Inherited wisdom: grounding unavailable for ticket %s", ticket.id, exc_info=True
        )
        return {}, True


def _anchors_json(row: dict[str, Any]) -> str:
    """The claim's stored anchors, as the column spells them.

    Re-encoded rather than carried through as objects: the lookup's contract
    is `(claim_id, anchors_json)`, which is what the write path stored and what
    `claim_verdicts` decodes. An unanchored claim sends "", and gets no entry.
    """
    anchors = row.get("anchors")
    return json.dumps(anchors) if anchors else ""


def _bullet(entry: str) -> str:
    """One checkpoint as one list item, however many lines it spans.

    A checkpoint is a heading and three fields. Before entries were delimited
    each of those arrived here as its own entry and a flat `- {entry}` was
    accurate; now that the whole thing is one entry, continuation lines have to
    be indented under the marker or the blank line between its fields ends the
    list and the fields read as loose prose belonging to nothing.
    """
    head, *rest = entry.splitlines()
    return "\n".join([f"- {head}", *(f"  {line}" if line.strip() else "" for line in rest)])


@dataclass(frozen=True, slots=True)
class _Section:
    """The assembled text, and how many entries are actually in it."""

    text: str
    #: Length before any cut, so "was anything lost" is never inferred from `text`.
    full_chars: int
    checkpoints: int
    #: The first this many of the learnings passed in, which are best first.
    learnings: int


_NOTHING_TO_SAY = _Section(text="", full_chars=0, checkpoints=0, learnings=0)
_INTRO = "\n".join(
    [
        "Decisions and context already recorded for this ticket. Treat them as",
        "settled unless you find evidence otherwise — do not re-derive them.",
    ]
)
_CHECKPOINTS_HEADING = "\n\n### Checkpoints from earlier stages"
_LEARNINGS_HEADING = "\n\n### Related learnings"


def _assemble(checkpoints: list[str], hits: list[str], max_chars: int) -> _Section:
    """The prompt section within `max_chars`, or nothing when there is nothing to say.

    When it does not fit, learnings keep their share and the checkpoints are cut.
    The newest checkpoint comes first, so what goes is the tail of the oldest.
    """
    if not checkpoints and not hits:
        return _NOTHING_TO_SAY
    bullets = ["\n" + _bullet(entry) for entry in checkpoints]
    lines = ["\n" + hit for hit in hits]
    checkpoint_text = _CHECKPOINTS_HEADING + "".join(bullets) if bullets else ""
    learning_text = _LEARNINGS_HEADING + "".join(lines) if lines else ""
    full = _INTRO + checkpoint_text + learning_text
    if len(full) <= max_chars:
        return _Section(full, len(full), len(bullets), len(lines))

    spare = max_chars - len(_INTRO) - len(checkpoint_text)
    kept = _shortened(lines, max(max_chars // LEARNINGS_SHARE, spare) - len(_LEARNINGS_HEADING))
    learning_text = _LEARNINGS_HEADING + "".join(kept) if kept else ""
    room = max(0, max_chars - len(_INTRO) - len(learning_text))
    shown, count = _cut_checkpoints(checkpoint_text, bullets, room)
    # The slice is only for a cap smaller than the intro itself; the parts are
    # already sized to fit any other.
    return _Section((_INTRO + shown + learning_text)[:max_chars], len(full), count, len(kept))


def _shortened(lines: list[str], budget: int) -> list[str]:
    """The best lines, shortened so together they fit `budget`.

    Room is shared evenly, and what a short line leaves unused goes to the long
    ones. Only when an even share says too little are the last-ranked dropped.
    """
    kept = lines[: max(0, budget) // MIN_LEARNING_CHARS]
    shares: dict[int, int] = {}
    by_length = sorted(range(len(kept)), key=lambda index: len(kept[index]))
    for done, index in enumerate(by_length):
        shares[index] = min(len(kept[index]), budget // (len(kept) - done))
        budget -= shares[index]
    return [
        line if len(line) <= shares[index] else line[: shares[index] - 1] + "…"
        for index, line in enumerate(kept)
    ]


def _cut_checkpoints(text: str, bullets: list[str], room: int) -> tuple[str, int]:
    """`text` cut to `room`, and how many checkpoints any of it still shows."""
    if len(text) <= room:
        return text, len(bullets)
    marker = CUT_MARKER if room > len(CUT_MARKER) else ""
    cut = room - len(marker)
    count = 0
    offset = len(_CHECKPOINTS_HEADING)
    for bullet in bullets:
        # "\n- " opens every bullet; reaching past it means some of it is shown.
        if offset + len("\n- ") >= cut:
            break
        count += 1
        offset += len(bullet)
    return text[:cut] + marker, count
