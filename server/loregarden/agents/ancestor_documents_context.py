"""The ancestor-document block, rendered per document's delivery policy and
fitted to its own character budget.

Finding F3: a stage agent on a ticket under an initiative is handed the
ticket's own description, criteria, plan and stage digest, and nothing from its
ancestors — so it does not know the architecture, domain model and decision
documents exist unless it *thinks* to call `loregarden_list_artifacts`. An agent
that must think to call a tool re-creates the failure LG-DOCS fixed. This block
puts the documents in the prompt, and names the tool and the argument that read
one in full.

Thin on purpose, in the shape of `sibling_claims_context` and
`verified_locations_context`. It decides five things:

1. **Who gets it.** Everyone. No initiative id, no workspace, no agent id and no
   `stage_key` test. A verifier gets it too, unlike the plan and the stage
   digest: an ancestor document index is not a prior stage's reasoning, it is
   the brief, written outside any run, and withholding it from verify
   re-creates Finding F3 for verify.
2. **What it carries.** What each document's own delivery policy
   (`services/tickets/document_delivery.py`) says: its whole body (`inline`),
   its title, summary and id (`pointer`, the default), or nothing (`omit`).
   Critical documents come first, and each says whether it outlives a
   context compaction.
3. **How it fits.** The builder fits its own output to
   `settings.ancestor_documents_block_chars`. `titled_block`'s cut leaves no
   mark in the text it keeps, so a completeness line inside a block it later
   cut would lie. Here an inline body that does not fit becomes a pointer that
   says so, and a pointer that does not fit is dropped and counted.
4. **Whether the set is whole.** The block opens with a line saying the set is
   complete, or a subset with the count withheld by policy and the count
   dropped for space.
5. **What a failure looks like.** This function never raises, and never returns
   `""` on failure. `""` means one thing only: this chain carries no documents.
   A failure returns a short block saying the index could not be built, logged
   at `warning` — because `""` on failure is indistinguishable from nothing to
   show, which is the rule `verified_locations_context` already follows.

The reader is `services/tickets/ticket_documents.document_index`. Measured
read-only on the live database 2026-12-18: reading and parsing this control
plane's worst chain (176 artifact rows, 17.86 MB of `content_json`, 103
documents) costs 45 ms, next to a CLI agent spawn.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from loregarden.agents.prompt_blocks import ProducedValue
from loregarden.config import settings
from loregarden.models.domain import Ticket
from loregarden.models.domain.document_anchor_enums import DocumentFreshness
from loregarden.services.tickets.document_delivery import (
    DeliveryFrequency,
    DeliveryMode,
    DocumentDelivery,
    delivery_of,
)
from loregarden.services.tickets.ticket_documents import document_body, document_index
from sqlmodel import Session

logger = logging.getLogger(__name__)

HEADING = "## Ancestor documents (architecture and decisions, on this ticket and above it)"

#: The heading of the block a resumed turn's message restates every_turn documents under.
EVERY_TURN_HEADING = "## Standing ancestor documents (restated on every turn)"

#: How many documents the block renders. Critical documents are exempt: they
#: all render, and non-critical ones fill only the slots they leave. The reader
#: is therefore asked for every document, since the oldest one on the chain may
#: be the critical one, and the limit is applied here after reading policies.
ANCESTOR_DOCUMENT_LIMIT = 20

#: The producer name on every `ProducedValue` this module registers.
PRODUCER = "ancestor_documents"

_SEPARATOR = "\n\n"

_INTRO = (
    "Documents on this ticket and every ticket above it — the brief this work sits "
    "inside, written outside any run. Each renders per its own delivery policy, named "
    "under its title: inline carries the body, pointer only the summary. Read any one "
    "in full with `loregarden_read_artifact`, passing the `artifact_id` beside it."
)

_EVERY_TURN_INTRO = (
    "These ancestor documents are marked every_turn, so each resumed turn restates "
    "them. Read any one in full with `loregarden_read_artifact`, passing the "
    "`artifact_id` beside it."
)

_COMPLETE_LINE = "This set is complete: no document on this chain was withheld or left out."

#: Said when the index returned one past the limit. It states no count on
#: purpose: `_MAX_INDEX_SCAN = 500` bounds what the reader even looks at, so any
#: total above 500 rows would be a lie — and a sentence stating a number it
#: cannot support is the failure this ticket reports elsewhere, wearing the
#: fix's hat.
_OVERFLOW_LINE = (
    "There are more documents on this chain than are shown here. List the rest "
    "with `loregarden_list_artifacts`."
)

_NO_SUMMARY = "This document has no summary; read it in full to see what it says."

_DID_NOT_FIT = (
    "Its body did not fit this block's space, so it is shown as a pointer: read it in "
    "full with `loregarden_read_artifact`, passing the artifact_id above."
)

#: A run of `#` at the start of a line, in writer-supplied prose.
_LINE_LEADING_HASHES = re.compile(r"^(#+)", re.MULTILINE)


@dataclass(frozen=True)
class _Document:
    item: dict[str, Any]
    delivery: DocumentDelivery

    @property
    def artifact_id(self) -> str:
        return str(self.item.get("artifact_id") or "")


@dataclass(frozen=True)
class _Fitted:
    sections: list[str]
    dropped: list[_Document]


def _one_line(text: str) -> str:
    """*text* with every newline folded away, so it cannot leave its own line.

    A title is rendered after this block's `### `, which puts anything past a
    newline in it at the start of a line of its own.
    """
    return " ".join(text.split())


def _no_forged_heading(text: str) -> str:
    r"""*text* with any line-leading `#` escaped, so it cannot open a section.

    A document's title, summary and inline body are writer-supplied prose that
    reaches the prompt verbatim, and `write_document` neither caps nor escapes
    them. A line beginning `## ` inside one forges a top-level prompt block:
    `## Agent Role` is a section this control plane writes, so the agent is
    handed two of them and cannot tell which is the control plane's — on every
    stage of every ticket under the one the document sits on. It also decides
    where this block ENDS, since `_scope_region` stops at the next `## ` at a
    line start, so every document rendered after it is named in an `Unconsumed
    prompt context` row on a run that dropped nothing: the notice whose whole
    subject is silent loss crying loss where there was none.

    Escaped rather than stripped: the `#` is part of what the author wrote, and
    a summary that reads `\## Agent Role` says so while opening nothing. And
    fixed here, in the one renderer that puts these fields into a prompt, rather
    than in `write_document`: the hazard is this block's own structure, not the
    stored text, and a document written before today is already in the database.
    """
    return _LINE_LEADING_HASHES.sub(r"\\\1", text)


def _title(item: dict[str, Any]) -> str:
    return _one_line(str(item.get("title") or "")) or "(untitled)"


def _policy_line(delivery: DocumentDelivery) -> str:
    return " · ".join(
        [
            "critical" if delivery.critical else "not critical",
            "every turn"
            if delivery.frequency == DeliveryFrequency.EVERY_TURN
            else "first turn only",
            delivery.mode.value,
        ]
    )


def _standing(delivery: DocumentDelivery) -> str:
    """What the document's critical flag means for the rest of the run.

    The id is not repeated here: the header names it once, and a fresh prompt
    carries each document's id exactly once.
    """
    every_turn = delivery.frequency == DeliveryFrequency.EVERY_TURN
    if delivery.critical:
        return (
            "Critical: this document stays in force for the whole run. If a context "
            "compaction or reset has removed its text from view, re-read it with "
            "`loregarden_read_artifact`, passing the artifact_id above, before acting."
            + (" Every resumed turn restates it." if every_turn else "")
        )
    if every_turn:
        return (
            "Not critical: it informed the start of the run. Each resumed turn restates "
            "it, but it is not restated after a compaction."
        )
    return "Not critical: it informed the start of the run and is not restated after a compaction."


def _render(document: _Document, *, body: str = "", note: str = "") -> str:
    """One document as its own `### ` section: its body when *body* is given,
    otherwise the pointer shape (title, summary, artifact id).

    The `###` heading is load-bearing rather than decorative: it is the
    boundary `_cut_at_section` and `_scope_region` both read, which is why a
    document's own text must not be able to produce one.
    """
    item = document.item
    if body:
        content = _no_forged_heading(body.strip())
    else:
        content = _no_forged_heading(str(item.get("summary") or "").strip()) or _NO_SUMMARY
    lines = [
        f"### {_title(item)}",
        f"{item.get('kind') or '?'} · {item.get('external_id') or '?'} · "
        f"depth {item.get('depth')} · artifact_id {item.get('artifact_id')}",
        _policy_line(document.delivery),
        _standing(document.delivery),
    ]
    return "\n".join([*lines, *([note] if note else []), content])


def _not_fresh(document: _Document) -> str:
    """ "" when this document's body may be served to an agent, else why it may not.

    The freshness state rode in on the listing row (`document_index`), so this
    costs no read of its own. A document that is not FRESH renders as a POINTER
    carrying its state: it may no longer describe the sources it was derived
    from, and a stage prompt is the one place a stale brief does the most damage
    (lg-code-knowledge-1189 AC7).
    """
    state = str(document.item.get("freshness") or "")
    if not state or state == DocumentFreshness.FRESH.value:
        return ""
    return (
        f"Body withheld: this document's anchor state is `{state}`, so it may no longer "
        "describe the sources it derives from. Its summary and id are below; an operator "
        "re-anchors it per document before an agent is served its text."
    )


def _candidates(session: Session, document: _Document) -> Iterator[str]:
    """The renderings of *document* to try, most complete first."""
    withheld = _not_fresh(document)
    if withheld:
        yield _render(document, note=withheld)
        return
    if document.delivery.mode == DeliveryMode.INLINE:
        body = document_body(session, document.artifact_id)
        if body.strip():
            yield _render(document, body=body)
        else:
            logger.warning(
                "Inline ancestor document %s has no readable body; rendering it as a pointer",
                document.artifact_id,
            )
        yield _render(document, note=_DID_NOT_FIT)
        return
    yield _render(document)


def _fit(session: Session, documents: list[_Document], budget: int) -> _Fitted:
    """Each document in its most complete rendering that still fits *budget*.

    A document whose every rendering is too long is dropped, and later, shorter
    ones are still tried: a dropped document is counted and named either way.
    Except that once a critical document is dropped, no non-critical one is
    placed, so space never goes to a lesser document while a critical one is out.
    """
    sections: list[str] = []
    dropped: list[_Document] = []
    remaining = budget
    critical_dropped = False
    for document in documents:
        if critical_dropped and not document.delivery.critical:
            dropped.append(document)
            continue
        for candidate in _candidates(session, document):
            cost = len(_SEPARATOR) + len(candidate)
            if cost <= remaining:
                sections.append(candidate)
                remaining -= cost
                break
        else:
            dropped.append(document)
            critical_dropped = critical_dropped or document.delivery.critical
    return _Fitted(sections=sections, dropped=dropped)


def _documents(items: list[dict[str, Any]]) -> list[_Document]:
    return [
        _Document(
            item=item,
            delivery=delivery_of(
                {"delivery": item.get("delivery")}, artifact_id=str(item.get("artifact_id") or "")
            ),
        )
        for item in items
    ]


def _critical_first(documents: list[_Document]) -> list[_Document]:
    return [doc for doc in documents if doc.delivery.critical] + [
        doc for doc in documents if not doc.delivery.critical
    ]


def _delivered(items: list[dict[str, Any]]) -> tuple[list[_Document], int]:
    """(every document not omitted by policy, critical first; the count omitted)."""
    documents = _documents(items)
    delivered = [doc for doc in documents if doc.delivery.mode != DeliveryMode.OMIT]
    return _critical_first(delivered), len(documents) - len(delivered)


def _split(items: list[dict[str, Any]]) -> tuple[list[_Document], int, bool]:
    """(the documents to render, critical first; the count omitted by policy;
    whether any lay past `ANCESTOR_DOCUMENT_LIMIT`).

    Every critical document renders, however many there are and however old;
    non-critical ones take only the slots left under the limit.
    """
    delivered, omitted = _delivered(items)
    critical = [doc for doc in delivered if doc.delivery.critical]
    lesser = [doc for doc in delivered if not doc.delivery.critical]
    slots = max(0, ANCESTOR_DOCUMENT_LIMIT - len(critical))
    return critical + lesser[:slots], omitted, len(lesser) > slots


def _subset_line(omitted: int, dropped: int, overflow: bool) -> str:
    past_limit = (
        f", and further documents lie past the {ANCESTOR_DOCUMENT_LIMIT}-document limit"
        if overflow
        else ""
    )
    return (
        f"This set is a subset: {omitted} withheld by policy and {dropped} dropped for "
        f"space{past_limit}. List every document with `loregarden_list_artifacts`."
    )


def _completeness_line(omitted: int, dropped: int, overflow: bool) -> str:
    if omitted or dropped or overflow:
        return _subset_line(omitted, dropped, overflow)
    return _COMPLETE_LINE


def _register(produced: list[ProducedValue], documents: list[_Document]) -> None:
    """One `ProducedValue` per document this block was meant to carry.

    Keyed on the artifact id — never the title — and scoped to `HEADING`, so
    arrival is decided inside this block's own region of the prompt. Neither a
    title nor an id appears in the prompt only where this block puts it: the
    ticket's own description quotes titles verbatim, and the `Prior art — moved
    to a document` convention writes `Artifact id <uuid>` into it. A dropped
    document is registered too, so the unconsumed-context notice names it.
    """
    for document in documents:
        produced.append(
            ProducedValue(
                producer=PRODUCER,
                # One line here too: a label is one ` - ` detail line in the
                # notice, and `_losses` reads that artifact line by line.
                label=f"{document.item.get('external_id') or '?'} — {_title(document.item)}",
                token=document.artifact_id,
                scope=HEADING,
            )
        )


def _read_index(ticket: Ticket, session: Session) -> list[dict[str, Any]]:
    return document_index(session, ticket, limit=None)


def build_ancestor_documents_context(
    session: Session, ticket: Ticket, produced: list[ProducedValue]
) -> str:
    """The block's body, or "" when this ticket's chain carries no documents.

    Appends one `ProducedValue` per document it meant to render (see
    `_register`); none for an `omit` document, which nothing promised.
    """
    try:
        items = _read_index(ticket, session)
    except Exception as exc:  # noqa: BLE001 - degrades to a block that says so
        logger.warning(
            "Ancestor-document index could not be built for %s: %s",
            ticket.external_id,
            exc,
            exc_info=True,
        )
        return (
            f"The index of this ticket's ancestor documents could not be built "
            f"({type(exc).__name__}: {exc}), so this block is empty where documents "
            "may well exist. List them with `loregarden_list_artifacts` before "
            "assuming the chain carries none."
        )
    if not items:
        return ""
    documents, omitted, overflow = _split(items)
    tail = [_OVERFLOW_LINE] if overflow else []
    # The line's longest form, so the sections fit whatever it ends up saying.
    longest_line = max(len(_COMPLETE_LINE), len(_subset_line(omitted, len(documents), overflow)))
    frame = (
        len(_INTRO) + len(_SEPARATOR) + longest_line + sum(len(_SEPARATOR) + len(t) for t in tail)
    )
    fitted = _fit(session, documents, settings.ancestor_documents_block_chars - frame)
    _register(produced, documents)
    line = _completeness_line(omitted, len(fitted.dropped), overflow)
    return _SEPARATOR.join([_INTRO, line, *fitted.sections, *tail])


def build_every_turn_documents_context(session: Session, ticket: Ticket) -> str:
    """The every_turn documents, restated in a resumed turn's message; "" when none.

    A resumed session keeps the system prompt it started under, so this is the
    only way a later turn sees them again. Not bounded by
    `ANCESTOR_DOCUMENT_LIMIT`: every delivered every_turn document is named.
    Fitted to the same budget as the stage prompt's block; the note naming
    what did not fit is reserved before fitting and never cut, so each
    every_turn document's artifact_id reaches the turn either way.
    """
    try:
        items = _read_index(ticket, session)
    except Exception as exc:  # noqa: BLE001 - degrades to a block that says so
        logger.warning(
            "Every-turn ancestor documents could not be read for %s: %s",
            ticket.external_id,
            exc,
            exc_info=True,
        )
        return (
            f"{EVERY_TURN_HEADING}\n\nThe ancestor documents marked every_turn could not "
            f"be read ({type(exc).__name__}: {exc}). List them with "
            "`loregarden_list_artifacts` and re-read the ones that apply."
        )
    delivered, _ = _delivered(items)
    standing = [doc for doc in delivered if doc.delivery.frequency == DeliveryFrequency.EVERY_TURN]
    if not standing:
        return ""
    frame = (
        len(EVERY_TURN_HEADING)
        + len(_SEPARATOR)
        + len(_EVERY_TURN_INTRO)
        + len(_SEPARATOR)
        + len(_dropped_note(standing))
    )
    fitted = _fit(session, standing, settings.ancestor_documents_block_chars - frame)
    note = [_dropped_note(fitted.dropped)] if fitted.dropped else []
    body = _SEPARATOR.join([_EVERY_TURN_INTRO, *fitted.sections, *note])
    return f"{EVERY_TURN_HEADING}{_SEPARATOR}{body}"


def _dropped_note(dropped: list[_Document]) -> str:
    ids = ", ".join(doc.artifact_id for doc in dropped)
    return (
        f"{len(dropped)} of them did not fit here: artifact_id {ids}. Read each with "
        "`loregarden_read_artifact`, or list them with `loregarden_list_artifacts`."
    )
