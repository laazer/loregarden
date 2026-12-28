"""Dispatch for the memory, learning, blog and checkpoint tools.

This is one of the two agent-facing readers of durable memory, so it carries
the grounding verdict (lg-code-knowledge-368). On the way in, an `anchors`
argument is resolved against the RUN's own checkout BEFORE the write and the
whole write is refused if it cannot be: a claim stored ungrounded when its
author asked for grounding is the silent failure that ticket exists to
remove. On the way out, a `loregarden_search_memory` hit that carries anchors
gains a `grounding` object; one that does not gains nothing at all.

Split from `mcp.tools`, which sits on its 1500-line cap and had reached it twice
in a day. These handlers are one concern — everything that writes to or reads
from the memory layer — and they share no state with the ticket and stage
dispatch they were interleaved with.

The session and the memory store are passed in rather than built here: this
module decides what a tool call means, not where the store lives
(lg-workflow-integrity-568, incidentally, while fixing the slot leak).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, NamedTuple

from sqlmodel import Session, select

from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.models.domain import (
    AgentRun,
    GroundingVerdict,
    MemoryOriginKind,
    Ticket,
    Workspace,
)
from loregarden.models.domain.enums import MemoryStoreState
from loregarden.services import memory_claim_scope
from loregarden.services.artifact_service import block_ticket_for_unresolved_blocker
from loregarden.services.initiative_coverage import initiative_workspace_slugs
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.operations.memory_discredit import refuse_unreasoned_discredit
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.retrieval_basis import envelope_partial, index_envelope
from loregarden.services.retrieval_ordering import Ordering
from loregarden.services.retrieval_verdict import diagnostic_from_search_result
from loregarden.services.symbol_map.freshness import map_status
from loregarden.services.symbol_map.grounding import (
    UNGROUNDED_FALLBACK,
    ClaimGrounding,
    SymbolMapUnavailableError,
    anchor_payloads,
    claim_verdicts,
    resolve_anchors,
)
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root

logger = logging.getLogger(__name__)

#: The tools this module owns. Kept beside the dispatch it gates rather than in
#: `mcp.tools`, so adding a memory tool touches one file.
MEMORY_TOOL_NAMES = frozenset(
    {
        "loregarden_append_learning",
        "loregarden_upsert_memory",
        "loregarden_upsert_blog_post",
        "loregarden_append_checkpoint",
        "loregarden_search_memory",
    }
)


def _resolved_slug(session: Session, workspace_slug: str) -> str:
    """Resolve the slug to a `Workspace` row once, here at the boundary.

    It used to be passed straight through, unresolved, so a typo returned an
    empty hit list — the most expensive wrong answer this tool can give, and
    the one indistinguishable from "nothing is known". The typed condition
    reaches the agent as a shaped reply with a remedy rather than as `[]`.

    **Only the exact empty string is the shared-base case.** This used to
    `.strip()` first, which quietly turned a slug of spaces into "no slug
    given" — and an empty slug resolves to the shared BASE graph file, which
    holds every tenant's rows and is filtered by `workspace_slug` only when
    that slug is non-empty. One MCP argument of `"   "` therefore read another
    workspace's memory. `memory_scope.graph_path_for_workspace` rejects
    whitespace correctly; stripping here meant it was never asked.

    So no normalisation happens before the lookup, and **an empty slug is
    refused too**. That is the half the strip was hiding: the MCP argument
    coercer (`tool_args.coerce_optional_string`) also strips, so by the time
    a handler sees it a slug of spaces has *already* become `""` — fixing
    this function alone would leave the leak reachable through the real
    transport. There is no legitimate every-tenant memory search for an
    agent: the memory protocol requires `workspace_slug` on every call, and
    the run prompt always carries one.

    Whitespace, padding, a typo and an omitted argument therefore take the
    same route — a shaped reply naming what was passed. Repairing a slug on
    the agent's behalf is how the wrong scope gets queried silently.
    """
    found = (
        session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
        if workspace_slug
        else None
    )
    if not found:
        raise UnknownWorkspaceSlug(workspace_slug)
    return found.slug


def _search_scope(session: Session, own_slug: str, ticket_id: str, run_id: str) -> list[str]:
    """The workspaces this search reads, the caller's own first.

    An initiative's knowledge is shared by every workspace it reaches
    (lg-carry-product-829), so recall widens to that scope — but only once a
    TICKET is known, because a ticket is what an initiative covers.

    Three sources, in order: the explicit `ticket_id`, then the ticket of the
    `AgentRun` making the call, then neither. The run is the one that makes
    this reach the agents it is for: the handler already holds `run_id` and
    `AgentRun.ticket_id` resolves the ticket, so an orchestrated stage gets
    initiative scope with no argument and no prompt change. An agent that has
    to pass its own ticket id will not.

    `initiative_id` would have been the other argument, and it is the wrong
    one: an agent knows its ticket — the run prompt states it — and would have
    to look its initiative up.

    When neither resolves, the scope is `[own_slug]`, which is exactly
    today's behaviour. A `ticket_id` naming no ticket takes that same route
    rather than raising or widening: a typo must not become a wider read.

    The caller's own slug is forced first whatever the derivation says,
    because it is the workspace the reply's `workspace_slug` names and the one
    the vault leg reads alone. It is NOT the workspace grounding verdicts are
    computable against: this argument may name a workspace the run is not
    standing in, so `_annotate_search` keys its partition on the run's own
    checkout instead.
    """
    ticket = _resolved_ticket(session, ticket_id, run_id)
    if ticket is None:
        return [own_slug]
    derived = initiative_workspace_slugs(session, ticket)
    return [own_slug, *(slug for slug in derived if slug != own_slug)]


def _resolved_ticket(session: Session, ticket_id: str, run_id: str) -> Ticket | None:
    """The ticket a search derives its scope from, by id, slug, or the run."""
    if ticket_id:
        found = (
            session.get(Ticket, ticket_id)
            or session.exec(select(Ticket).where(Ticket.external_id == ticket_id)).first()
        )
        return found
    run = session.get(AgentRun, run_id) if run_id else None
    return session.get(Ticket, run.ticket_id) if run is not None and run.ticket_id else None


def _search_envelope(result: dict[str, Any]) -> dict[str, Any]:
    """The reply an agent reads: hits, the basis, verdict, and one `partial` field.

    `partial` is a mapping of key to VALUE, never a list of key names: the
    producer already holds the answer behind each flag, and naming only the
    key would discard it. A degraded leg appears as its `MemoryStoreState`,
    not as the word "graph".

    The verdict diagnostic rides beside basis (lg-code-knowledge-1140); Ordering
    on a hit is not a confidence.
    """
    basis = result["basis"]
    partial = envelope_partial(
        basis,
        extra={
            kind: state.value
            for kind, state in basis.legs.items()
            if state is not MemoryStoreState.READ
        },
    )
    diagnostic = diagnostic_from_search_result(result)
    return {
        **result,
        "obsidian": [_json_safe_hit(row) for row in (result.get("obsidian") or [])],
        "graph": [_json_safe_hit(row) for row in (result.get("graph") or [])],
        "basis": basis.as_dict(),
        "partial": partial,
        "verdict": diagnostic.as_dict(),
        "verdict_diagnostic": diagnostic.as_dict(),
    }


def _json_safe_hit(row: Any) -> Any:
    """Serialize Ordering on a hit without claiming it is a confidence number."""
    if type(row) is not dict:
        return row
    out = dict(row)
    for key in ("overlap", "ordering"):
        value = out.get(key)
        if type(value) is Ordering:
            out[key] = value.as_dict()
    return out


def _write_origin(
    session: Session, *, orchestrated: bool, run_id: str
) -> tuple[MemoryOriginKind | None, str | None]:
    """Who produced a memory write arriving over MCP — as far as the transport knows.

    `orchestrated` is set only by Loregarden's own supervised agent CLI runs,
    so it is a real signal of an agent. Anything else (an operator's terminal,
    `curl`, an external orchestrator, the in-process CLI) cannot be told apart
    and is recorded as unknown rather than guessed.

    `run_id` rides beside it (`mcp/caller.py`) and becomes the `origin_ref`
    only when it names a real run: a reference to a run that does not exist
    would send the operator looking for it. An unknown id is still an agent
    write, with the reference left unknown and the mismatch logged.
    """
    if not orchestrated:
        return None, None
    if not run_id:
        return MemoryOriginKind.AGENT, None
    if session.get(AgentRun, run_id) is None:
        logger.warning("memory write names unknown run %r; origin_ref left unset", run_id)
        return MemoryOriginKind.AGENT, None
    return MemoryOriginKind.AGENT, run_id


#: What S2 says when the call carries no run. The verdict is a comparison
#: against a CHECKOUT, and with no run there is none — saying MISSING would
#: invent a fact out of a missing argument.
_NO_RUN_REASON = "this call carries no run, so there is no checkout to verify against"


class RunCheckout(NamedTuple):
    """The tree a run is standing in, and whose workspace it is.

    `workspace_slug` rides beside the id because grading needs BOTH: the id
    selects the symbol-map partition, and the slug is what a memory hit's own
    `workspace_slug` has to be compared against to know whether this checkout
    could have the code the claim describes. Deriving the slug at the call
    site from anything else — the requested `workspace_slug` argument, say —
    answers a different question.
    """

    workspace_id: str
    root: Path
    workspace_slug: str


def _run_checkout(session: Session, run_id: str) -> RunCheckout | None:
    """The workspace and the tree a run is standing in, or None (D8).

    `AgentRun` -> `ticket_id`/`workspace_id` -> `resolve_ticket_root`. A
    workspace-scoped run (Home chat, `ticket_id` None) falls back to the
    workspace root. Anchors resolve against THIS tree and not the primary
    checkout: a run working in a linked worktree writes about the code in
    front of it.
    """
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None:
        return None
    workspace = session.get(Workspace, run.workspace_id)
    if workspace is None:
        return None
    ticket = session.get(Ticket, run.ticket_id) if run.ticket_id else None
    root = (
        resolve_ticket_root(session, ticket, workspace)
        if ticket is not None
        else Path(workspace.repo_path)
    )
    return RunCheckout(workspace.id, root, workspace.slug)


def _resolved_anchors(
    session: Session, arguments: dict[str, Any], run_id: str
) -> list[dict[str, Any]] | None:
    """The anchor records to store, or None when the write asked for none.

    Runs BEFORE the write, and every failure raises rather than downgrading:
    there is no partial record and no silent anchor-stripped row.
    """
    names = list(arguments.get("anchors") or [])
    if not names:
        return None
    checkout = _run_checkout(session, run_id)
    if checkout is None:
        raise SymbolMapUnavailableError(
            "this call names no run that can be resolved to a checkout, so there is "
            "no tree to resolve an anchor against. To record the claim as it "
            f"stands, {UNGROUNDED_FALLBACK}"
        )
    return anchor_payloads(resolve_anchors(session, checkout.workspace_id, checkout.root, names))


def _grounding_block(
    claim: ClaimGrounding | None,
    anchors: list[dict[str, Any]],
    *,
    reason: str = _NO_RUN_REASON,
) -> dict[str, Any]:
    """One hit's `grounding` object: the verdict, every anchor, and the reason.

    UNVERIFIABLE always carries a human-readable reason naming which cause it
    was. A verdict of UNVERIFIABLE with no reason is a defect, not a terse
    reply, so each ungraded cause states its own — the call carrying no run,
    or the claim belonging to another workspace.

    The anchors survive either way. An anchored claim nobody could grade is
    not the no-entry case, which `claim_verdicts` reserves for a claim that
    was never anchored at all.
    """
    if claim is None:
        return {
            "verdict": GroundingVerdict.UNVERIFIABLE.value,
            "anchors": [
                {
                    "qualified_name": anchor["qualified_name"],
                    "status": GroundingVerdict.UNVERIFIABLE.value,
                    "location": "",
                }
                for anchor in anchors
            ],
            "reason": reason,
        }
    return {
        "verdict": claim.verdict.value,
        "anchors": [
            {
                "qualified_name": check.qualified_name,
                "status": check.verdict.value,
                "location": check.location,
            }
            for check in claim.checks
        ],
        "reason": claim.reason,
    }


def _annotate_search(session: Session, result: dict[str, Any], run_id: str) -> dict[str, Any]:
    """Add `grounding` to every ANCHORED graph hit, and to nothing else.

    An unanchored node's JSON is byte-identical to what it was, so no existing
    reader of this reply is touched. The verdicts are one batched call for the
    whole page: at 20 hits, a lookup per hit is twenty derivations of the same
    partition.

    **Hits are partitioned by the workspace they came OUT OF against the
    workspace of the RUN'S OWN CHECKOUT — never against the slug the caller
    asked for.** `claim_verdicts` resolves every anchor against one checkout's
    partition and knows nothing about scope: that is correct, and it is why
    the partition belongs here, the only place that knows where a hit came
    from. Graded against a checkout that never held the code, a foreign
    anchored learning resolves to `MISSING` — the worst-severity verdict,
    asserting a deletion nobody observed, about code that simply lives
    elsewhere. So a hit from outside this checkout's workspace is UNVERIFIABLE
    with a reason naming the workspace the claim belongs to, and a hit from
    this checkout's own workspace is graded exactly as it was.

    The requested `workspace_slug` is the WRONG key and was the first answer
    here. It is only incidentally the run's own workspace: a run standing in
    `kb` may legitimately pass `workspace_slug=kb-other`, and keying on the
    argument then classified every `kb-other` hit as this checkout's own and
    handed it to a partition that had never seen its anchors — `missing`,
    with no reason, which is Risk 1 verbatim. The grading question is "is this
    claim's code in the tree in front of me", so only the tree can answer it.
    `agents/executors/cli.py` runs this same partition with no slug argument
    at all, so keying on the checkout is also the one key both sites can share.

    Grading nothing because the scope is wider than one workspace is the other
    wrong answer: an agent searching with initiative scope would lose
    grounding on its OWN learnings, silently.

    With no resolvable run there is no checkout to compare against and none to
    grade against either, so every anchored hit takes the no-run reason —
    which is the true cause, and a stronger statement than calling hits
    foreign to a checkout that was never identified.
    """
    hits = result.get("graph") or []
    anchored = [(hit["id"], hit["anchors"]) for hit in hits if hit.get("anchors")]
    if not anchored:
        return result
    checkout = _run_checkout(session, run_id)
    foreign = (
        {
            hit["id"]: hit.get("workspace_slug") or ""
            for hit in hits
            if hit.get("anchors") and (hit.get("workspace_slug") or "") != checkout.workspace_slug
        }
        if checkout is not None
        else {}
    )
    graded: dict[str, ClaimGrounding] = {}
    envelope: dict[str, Any] = {}
    gradable = [(node_id, anchors) for node_id, anchors in anchored if node_id not in foreign]
    if checkout is not None and gradable:
        graded = dict(
            claim_verdicts(
                session,
                checkout.workspace_id,
                checkout.root,
                [(node_id, json.dumps(anchors)) for node_id, anchors in gradable],
            )
        )
        # Computed HERE and not at the top of this function: the envelope is a
        # statement about an index this reply read, and the two earlier
        # returns, plus a reply whose anchored hits are all foreign, read no
        # index at all. `claim_verdicts` discards the status it derived and
        # widening it is a nine-site migration (lg-code-knowledge-304), so this
        # is one more partition lookup and one more `rev-parse`, on a reply
        # that already paid for a batched grading call.
        status = map_status(session, checkout.workspace_id, checkout.root)
        envelope = index_envelope(
            indexed_sha=status.indexed_sha,
            age_ms=status.age_ms,
            freshness=status.freshness.value,
        )
    annotated = {
        node_id: _grounding_block(
            graded.get(node_id),
            anchors,
            reason=(
                memory_claim_scope.foreign_claim_reason(foreign[node_id])
                if node_id in foreign
                else _NO_RUN_REASON
            ),
        )
        for node_id, anchors in anchored
    }
    return {
        **result,
        **envelope,
        "graph": [
            {**hit, "grounding": annotated[hit["id"]]} if hit["id"] in annotated else hit
            for hit in hits
        ],
    }


def execute_memory_tool(
    session: Session,
    name: str,
    arguments: dict[str, Any],
    *,
    orchestrated: bool = False,
    run_id: str = "",
) -> str | None:
    """This module's entry point: run `name` if it is a memory tool, else None.

    Dispatch loregarden's memory/learnings/blog-post/checkpoint tools.
    Returns None if `name` isn't one of these (caller falls through).

    Takes a session for one reason: a checkpoint may declare an unresolved
    blocker, and that has to reach the ticket (430). Everything else here
    writes to the vault and needs no database at all.
    """
    if name not in MEMORY_TOOL_NAMES:
        return None

    memory = AgentMemoryService.from_settings()

    if name == "loregarden_append_learning":
        origin_kind, origin_ref = _write_origin(session, orchestrated=orchestrated, run_id=run_id)
        anchors = _resolved_anchors(session, arguments, run_id)
        result = memory.append_learning(
            ticket_id=arguments["ticket_id"],
            workspace_slug=arguments["workspace_slug"],
            content=arguments["content"],
            tags=arguments.get("tags"),
            title=arguments.get("title", ""),
            aliases=arguments.get("aliases"),
            origin_kind=origin_kind,
            origin_ref=origin_ref,
            anchors=anchors,
        )
        return json.dumps(result, indent=2)

    if name == "loregarden_upsert_memory":
        # A change to the flag needs a reason this tool does not carry
        # (`OperationId.MEMORY_DISCREDIT`); restating it passes, unchanged.
        refuse_unreasoned_discredit(
            memory,
            node_id=arguments.get("node_id", ""),
            workspace_slug=arguments["workspace_slug"],
            discredited=arguments.get("discredited"),
        )
        origin_kind, origin_ref = _write_origin(session, orchestrated=orchestrated, run_id=run_id)
        anchors = _resolved_anchors(session, arguments, run_id)
        result = memory.upsert_memory(
            node_id=arguments.get("node_id", ""),
            title=arguments["title"],
            body=arguments.get("body", ""),
            tags=arguments.get("tags"),
            ticket_id=arguments.get("ticket_id", ""),
            workspace_slug=arguments["workspace_slug"],
            origin_kind=origin_kind,
            origin_ref=origin_ref,
            anchors=anchors,
            # Who replaced the version this upsert overwrites. `origin_ref` is
            # the `agent_runs.id` `_write_origin` checked against the control
            # plane, so an absent, unsupervised or unknown run is None here and
            # the version records NULL — never the `run_code` the agent CLI
            # prints, which names no run log the operator could open.
            attribution=origin_ref,
        )
        return json.dumps(result, indent=2)

    if name == "loregarden_upsert_blog_post":
        result = memory.upsert_blog_post(
            ticket_id=arguments["ticket_id"],
            workspace_slug=arguments["workspace_slug"],
            title=arguments["title"],
            body=arguments["body"],
            tags=arguments.get("tags"),
            note_id=arguments.get("note_id", ""),
        )
        return json.dumps(result, indent=2)

    if name == "loregarden_append_checkpoint":
        result = memory.append_checkpoint(
            ticket_id=arguments["ticket_id"],
            workspace_slug=arguments["workspace_slug"],
            run_id=arguments["run_id"],
            entry=arguments["entry"],
        )
        if arguments.get("blocker"):
            # 430. The checkpoint is written first: the record of *why* must
            # survive even if resolving the ticket fails, and an operator
            # reading a blocked ticket needs the entry to already exist.
            ticket = OrchestrationCallbackService(session).resolve_ticket(
                ticket_id=arguments["ticket_id"],
                workspace_slug=arguments["workspace_slug"],
            )
            result = {
                **result,
                "blocked": True,
                "blocking_issues": block_ticket_for_unresolved_blocker(
                    session, ticket, entry=arguments["entry"]
                ),
            }
        return json.dumps(result, indent=2)

    if name == "loregarden_search_memory":
        slug = _resolved_slug(session, arguments.get("workspace_slug", ""))
        result = memory.search(
            arguments["query"],
            workspace_slugs=_search_scope(
                session, slug, str(arguments.get("ticket_id") or ""), run_id
            ),
            limit=int(arguments.get("limit") or 20),
        )
        return json.dumps(_annotate_search(session, _search_envelope(result), run_id), indent=2)

    raise ValueError(f"{name} is a memory tool with no handler")
