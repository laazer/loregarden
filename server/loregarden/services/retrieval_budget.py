"""Finding code through the index, and a run's budget of whole documents.

Two steps, in the order they are meant to be taken:

1. `find_candidates` resolves a name to where it is defined, out of the symbol
   map and AGENTS.md's task table. It opens no source file and costs nothing,
   so the budget is not spent on searching.
2. `read_documents` returns whole files and charges the run one per file. Past
   `DOCUMENT_BUDGET` it returns nothing: the limit is what the function hands
   back, not a sentence in a prompt asking for restraint.

Every call is a `RunRetrieval` row. Reads outside this function are not blocked
(an agent has a shell), so a search of the whole tree is recorded on the run
instead, by `agents/executors/tree_scan.py`.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import AgentRun, RetrievalStep, RunRetrieval
from loregarden.models.domain.symbol_map_enums import MapOutcome
from loregarden.services.code_map import MAP_FILENAME, lookup_entries, resolve_map_path
from loregarden.services.retrieval_basis import index_envelope
from loregarden.services.symbol_map import definitions_for, outline_for, suggest_names
from loregarden.services.term_overlap import terms
from loregarden.services.verified_locations.containment import inside
from pydantic import BaseModel
from sqlalchemy import func
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: Whole documents one run may read through the index. Nine runs in ten read
#: this many or fewer (1,085 of 1,200 since 2026-11-01, measured 2026-11-24).
DOCUMENT_BUDGET = 4

#: Most candidates one lookup returns.
MAX_CANDIDATES = 20

#: Most characters one document returns, under Claude Code's 25,000-token cap on
#: a tool result, past which the client replaces the result with an error.
MAX_DOCUMENT_CHARS = 60_000

_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")


class Candidate(BaseModel):
    path: str
    #: 0 when the index names the file and no line in it.
    line: int = 0
    name: str = ""
    #: What kind of thing it is, or the AGENTS.md task that points here.
    what: str = ""


class Candidates(BaseModel):
    candidates: list[Candidate]
    #: Matches past `MAX_CANDIDATES`.
    omitted: int = 0
    #: Names in the index close to one it does not hold.
    did_you_mean: list[str] = []
    #: How far to trust the index: `matches` is this exact commit.
    index_state: str
    #: The commit the index was built from, or `unknown` when there is no
    #: stamp to report. Produced with the two fields below by
    #: `retrieval_basis.index_envelope`, never spelled here.
    index_sha: str
    #: How long ago the index was BUILT, not how old its commit is; null
    #: exactly when the sha is unknown.
    index_age_ms: int | None
    #: A sentence, only once the index describes a commit this checkout has
    #: moved past. Null — never absent — in every other state.
    index_stale_warning: str | None = None
    files_behind: int = 0
    documents_remaining: int


class Document(BaseModel):
    path: str
    text: str
    lines: int
    #: Set when the file is longer than one reply; read the rest by line range.
    truncated: bool = False


class Documents(BaseModel):
    documents: list[Document]
    #: Paths the budget cut, in the order they were asked for.
    refused: list[str] = []
    #: Paths that are not a readable text file in this checkout. Not charged.
    unreadable: list[str] = []
    #: Paths that did not fit beside the ones returned. Not charged; ask again.
    deferred: list[str] = []
    budget: int = DOCUMENT_BUDGET
    documents_remaining: int
    note: str = ""


@dataclass(frozen=True)
class RunCheckout:
    """The run being charged and the tree it works in."""

    run: AgentRun
    root: Path


def documents_spent(session: Session, run_id: str) -> int:
    return session.exec(
        select(func.coalesce(func.sum(RunRetrieval.documents_granted), 0)).where(
            RunRetrieval.run_id == run_id
        )
    ).one()


def _remaining(session: Session, run_id: str) -> int:
    return max(0, DOCUMENT_BUDGET - documents_spent(session, run_id))


def _named_in_the_map(root: Path, query: str) -> list[Candidate]:
    """Rows of AGENTS.md's task table that share words with *query*, best first."""
    source = root / MAP_FILENAME
    wanted = terms(query)
    if not wanted or not source.is_file():
        return []
    scored = [
        (len(wanted & terms(" ".join([entry.task, *entry.paths, *entry.symbols]))), entry)
        for entry in lookup_entries(source.read_text(encoding="utf-8"))
    ]
    ranked = sorted((pair for pair in scored if pair[0]), key=lambda pair: -pair[0])
    return [
        Candidate(path=resolved.relative_to(root).as_posix(), what=entry.task)
        for _, entry in ranked
        for path in entry.paths
        if (resolved := resolve_map_path(root, path))
    ]


def find_candidates(session: Session, checkout: RunCheckout, query: str) -> Candidates:
    """Where *query* (a symbol, a path, or a task in words) is, without opening a file."""
    run, root = checkout.run, checkout.root
    as_path = query.strip().removeprefix("./")
    read = (
        outline_for(session, run.workspace_id, root, as_path)
        if "/" in as_path
        else definitions_for(session, run.workspace_id, root, as_path)
    )
    found = [
        Candidate(path=row.path, line=row.line, name=row.qualified_name, what=row.kind.value)
        for row in read.rows
    ]
    close: list[str] = []
    if not found:
        # Criterion 9 (lg-code-knowledge-1146). `if not found:` alone cannot
        # tell a CURRENT index that genuinely does not hold the name from no
        # index at all, and AGENTS.md's task table is a GUESS — guessing on
        # top of an answer is exactly the collapse the named outcome exists to
        # stop. So the guess is spent only where the read established nothing;
        # `suggest_names` below stays on `not found`, because a fuzzy
        # neighbour out of the index itself is most useful precisely when the
        # index answered and the name was not in it.
        #
        # `verified_locations/brief.py`'s three `.rows` reads are deliberately
        # NOT migrated onto this outcome: lg-code-knowledge-283 landed it with
        # its own freshness handling and its render path carries the verdict
        # separately. That exemption is stated here rather than left silent.
        if read.outcome is not MapOutcome.ANSWERED:
            found = _named_in_the_map(root, query)
        if _IDENTIFIER.fullmatch(as_path):
            close = suggest_names(session, run.workspace_id, root, as_path).rows
    session.add(
        RunRetrieval(run_id=run.id, step=RetrievalStep.INDEX, detail=query, budget=DOCUMENT_BUDGET)
    )
    session.commit()
    return Candidates(
        candidates=found[:MAX_CANDIDATES],
        omitted=max(0, len(found) - MAX_CANDIDATES),
        did_you_mean=close,
        # The envelope supplies `index_state` and the three fields beside it.
        # `files_behind` stays its own argument: it is this arm's alone, and
        # the second surface carrying the envelope never asked for it.
        **index_envelope(
            indexed_sha=read.status.indexed_sha,
            age_ms=read.status.age_ms,
            freshness=read.status.freshness.value,
        ),
        files_behind=read.status.files_behind,
        documents_remaining=_remaining(session, run.id),
    )


def _load(root: Path, path: str) -> Document | None:
    """*path* as a document, or None when it is no text file inside the checkout."""
    resolved = inside(root, path)
    if resolved is None or not resolved.is_file():
        return None
    try:
        body = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        logger.warning("could not read %s as text for a run's document budget", resolved)
        return None
    return Document(
        path=path,
        text=body[:MAX_DOCUMENT_CHARS],
        lines=len(body.splitlines()),
        truncated=len(body) > MAX_DOCUMENT_CHARS,
    )


def _fitting(documents: list[Document]) -> int:
    """How many leading documents share one reply; the first always does."""
    used = 0
    for count, document in enumerate(documents):
        used += len(document.text)
        if count and used > MAX_DOCUMENT_CHARS:
            return count
    return len(documents)


def _spent_note(refused: list[str]) -> str:
    if not refused:
        return ""
    return (
        f"This run's budget is {DOCUMENT_BUDGET} whole documents and it is spent. Read the lines "
        "you need by range instead (`sed -n 'A,Bp' path`), starting from the line the index gave."
    )


def read_documents(session: Session, checkout: RunCheckout, paths: list[str]) -> Documents:
    """At most the run's remaining budget of whole files, charged as they are returned."""
    readable: list[Document] = []
    unreadable: list[str] = []
    for path in dict.fromkeys(paths):
        document = _load(checkout.root, path)
        if document is None:
            unreadable.append(path)
        else:
            readable.append(document)

    # The insert takes SQLite's write lock, so two reads at once from one run
    # cannot both see the budget unspent.
    row = RunRetrieval(run_id=checkout.run.id, step=RetrievalStep.READ, budget=DOCUMENT_BUDGET)
    session.add(row)
    session.flush()
    remaining = _remaining(session, checkout.run.id)
    allowed, refused = readable[:remaining], readable[remaining:]
    fitting = _fitting(allowed)
    granted, deferred = allowed[:fitting], allowed[fitting:]
    row.detail = json.dumps([document.path for document in granted])
    row.documents_granted = len(granted)
    row.documents_refused = len(refused)
    session.commit()

    refused_paths = [document.path for document in refused]
    return Documents(
        documents=granted,
        refused=refused_paths,
        unreadable=unreadable,
        deferred=[document.path for document in deferred],
        documents_remaining=remaining - len(granted),
        note=_spent_note(refused_paths),
    )
