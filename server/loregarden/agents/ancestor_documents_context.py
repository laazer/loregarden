"""The ancestor-document index, bounded and made safe for a prompt.

Finding F3: a stage agent on a ticket under an initiative is handed the
ticket's own description, criteria, plan and stage digest, and nothing from its
ancestors — so it does not know the architecture, domain model and decision
documents exist unless it *thinks* to call `loregarden_list_artifacts`. An agent
that must think to call a tool re-creates the failure LG-DOCS fixed. This block
puts the index in the prompt, and names the tool and the argument that read one
in full.

Thin on purpose, in the shape of `sibling_claims_context` and
`verified_locations_context`. It decides three things:

1. **Who gets it.** Everyone. No initiative id, no workspace, no agent id and no
   `stage_key` test. A verifier gets it too, unlike the plan and the stage
   digest: an ancestor document index is not a prior stage's reasoning, it is
   the brief, written outside any run, and withholding it from verify
   re-creates Finding F3 for verify.
2. **What it carries.** Titles, summaries, kinds, ids — an index, not bodies.
   `loregarden_read_artifact` is the body path, and the block names it beside
   every `artifact_id`.
3. **What a failure looks like.** This function never raises, and never returns
   `""` on failure. `""` means one thing only: this chain carries no documents.
   A failure returns a short block saying the index could not be built, logged
   at `warning` — because `""` on failure is indistinguishable from nothing to
   show, which is the rule `verified_locations_context` already follows.

The reader is `services/tickets/ticket_documents.document_index`, reused
unchanged. Measured read-only on the live database 2026-12-18: reading and
parsing this control plane's worst chain (176 artifact rows, 17.86 MB of
`content_json`, 103 documents) costs 45 ms, next to a CLI agent spawn.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from loregarden.agents.prompt_blocks import ProducedValue
from loregarden.models.domain import Ticket
from loregarden.services.tickets.ticket_documents import document_index
from sqlmodel import Session

logger = logging.getLogger(__name__)

HEADING = "## Ancestor documents (architecture and decisions, on this ticket and above it)"

#: How many documents the block renders. Matches `document_index`'s own default.
#: The reader is asked for one MORE than this, as a sentinel: `limit=20` returns
#: twenty whether twenty or a hundred and three exist, so nothing observable
#: would distinguish a full chain from an overflowing one.
ANCESTOR_DOCUMENT_LIMIT = 20

#: The producer name on every `ProducedValue` this module registers.
PRODUCER = "ancestor_documents"

_INTRO = (
    "Titles and summaries of the documents on this ticket and every ticket above "
    "it — the brief this work sits inside, written outside any run. Read one in "
    "full with `loregarden_read_artifact`, passing the `artifact_id` named "
    "beside it; the bodies are not in this prompt."
)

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


#: A run of `#` at the start of a line, in writer-supplied prose.
_LINE_LEADING_HASHES = re.compile(r"^(#+)", re.MULTILINE)


def _one_line(text: str) -> str:
    """*text* with every newline folded away, so it cannot leave its own line.

    A title is rendered after this block's `### `, which puts anything past a
    newline in it at the start of a line of its own.
    """
    return " ".join(text.split())


def _no_forged_heading(text: str) -> str:
    r"""*text* with any line-leading `#` escaped, so it cannot open a section.

    A document's title and summary are writer-supplied prose that reaches the
    prompt verbatim, and `write_document` neither caps nor escapes them. A line
    beginning `## ` inside either one forges a top-level prompt block: `## Agent
    Role` is a section this control plane writes, so the agent is handed two of
    them and cannot tell which is the control plane's — on every stage of every
    ticket under the one the document sits on. It also decides where this block
    ENDS, since `_scope_region` stops at the next `## ` at a line start, so
    every document rendered after it is named in an `Unconsumed prompt context`
    row on a run that dropped nothing: the notice whose whole subject is silent
    loss crying loss where there was none.

    Escaped rather than stripped: the `#` is part of what the author wrote, and
    a summary that reads `\## Agent Role` says so while opening nothing. And
    fixed here, in the one renderer that puts either field into a prompt, rather
    than in `write_document`: the hazard is this block's own structure, not the
    stored text, and a document written before today is already in the database.
    """
    return _LINE_LEADING_HASHES.sub(r"\\\1", text)


def _render_document(item: dict[str, Any]) -> str:
    """One document as its own `### ` section.

    The `###` heading is load-bearing rather than decorative: `_cut_at_section`
    cuts at a heading of any depth, so when the character cap bites it drops
    WHOLE documents — which is what lets the truncation notice call the seam a
    document boundary and lets the unconsumed-context notice name exactly the
    documents that went. That is exactly why a document's own text must not be
    able to produce one: this renderer owns the boundaries inside the block.
    """
    title = _one_line(str(item.get("title") or "")) or "(untitled)"
    summary = _no_forged_heading(str(item.get("summary") or "").strip()) or _NO_SUMMARY
    return "\n".join(
        [
            f"### {title}",
            f"{item.get('kind') or '?'} · {item.get('external_id') or '?'} · "
            f"depth {item.get('depth')} · artifact_id {item.get('artifact_id')}",
            summary,
        ]
    )


def build_ancestor_documents_context(
    session: Session, ticket: Ticket, produced: list[ProducedValue]
) -> str:
    """The block's body, or "" when this ticket's chain carries no documents.

    Appends one `ProducedValue` per RENDERED document to `produced`, keyed on
    the artifact id — never the title — and scoped to `HEADING`, so arrival is
    decided inside this block's own region of the prompt. Both halves are the
    same rule: neither a title nor an id appears in the prompt only where this
    block puts it. The ticket's own description quotes titles verbatim, and the
    `Prior art — moved to a document` convention writes `Artifact id <uuid>`
    into it, so a whole-prompt check of either reads description prose as proof
    the block arrived and reports nothing when the block was dropped entirely.
    """
    try:
        items = document_index(session, ticket, limit=ANCESTOR_DOCUMENT_LIMIT + 1)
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
    shown = items[:ANCESTOR_DOCUMENT_LIMIT]
    sections = [_render_document(item) for item in shown]
    if len(items) > ANCESTOR_DOCUMENT_LIMIT:
        sections.append(_OVERFLOW_LINE)
    for item in shown:
        produced.append(
            ProducedValue(
                producer=PRODUCER,
                label=(
                    f"{item.get('external_id') or '?'} — "
                    # One line here too: a label is one ` - ` detail line in the
                    # notice, and `_losses` reads that artifact line by line.
                    f"{_one_line(str(item.get('title') or '')) or '(untitled)'}"
                ),
                token=str(item.get("artifact_id") or ""),
                scope=HEADING,
            )
        )
    return "\n\n".join([_INTRO, *sections])
