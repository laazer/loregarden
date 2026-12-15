"""Asking the shared library what it provides, with the basis the answer rests on.

`services/block_catalog.py` makes the answer available; this module is what stops
the answer being a lie. Six distinct facts can produce an empty list here —
nothing matched, no library workspace row, a `repo_path` that is not a
directory, and each of `build_catalog`'s three unreadable roots — and every one
of them reads downstream as "build it yourself" unless the reply says which it
was. The most expensive of them (nobody registered the library) would otherwise
read as the cheapest ("the library has no such block").

So every reply carries a `RetrievalBasis`, empty or not. It is
`services/retrieval_basis.py`'s own type, reused unchanged: a parallel basis
carrying the same three counts is the defect that module was written against, and
the two would drift on the next change to either.

**This function never raises and never answers a bare empty list for a read that
failed.** The catch around `build_catalog` is total on purpose — a
`PermissionError`, a decode error on one module, an `OSError` from an evicted
iCloud file are each outside the three roots the generator names — and every
caught failure is logged and reported in `reason`, never swallowed.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from loregarden.models.domain import Workspace
from loregarden.models.domain.memory_enums import MemoryStoreState, RetrievalEmptiness
from loregarden.services.block_catalog import BlockEntry, build_catalog
from loregarden.services.retrieval_basis import RetrievalBasis
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: The workspace row the library resolves through. lore-eden is registered in
#: this control plane with its own `repo_path`, so there is no fetch step, no
#: synced copy and nothing vendored — the source is the live tree.
LIBRARY_WORKSPACE_SLUG = "lore-eden"

#: Where inside that checkout the kit's own `package.json` lives. The library
#: publishes `@lore-eden/ui` from `ts/`; the repository root above it holds no
#: export map, so joining this is what makes the workspace row resolve to one.
KIT_SUBDIR = "ts"

#: The one leg this reply reports its store state on. One leg, named, because
#: `RetrievalBasis` already carries `legs` and a parallel field beside it is the
#: defect that type exists to refuse.
LIBRARY_LEG = "library"

_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")


def look_up_blocks(session: Session, *, query: str = "") -> dict[str, Any]:
    """What the shared library provides, narrowed by ``query``, with its basis.

    Returns `{entries, basis, reason}`. `reason` is `""` when nothing failed —
    a read that matched nothing is not a failure, and saying so there would
    turn the honest empty into a reported error.

    An empty ``query`` is a full read and is reported as `MATCHED`, not as
    `NO_TERMS`: "what is there" is the first question an agent asks, and no
    query means no narrowing rather than no corpus.
    """
    workspace = session.exec(
        select(Workspace).where(Workspace.slug == LIBRARY_WORKSPACE_SLUG)
    ).first()
    if workspace is None:
        return _could_not_look(
            RetrievalEmptiness.UNRESOLVED_SCOPE,
            MemoryStoreState.UNCONFIGURED,
            f"no `{LIBRARY_WORKSPACE_SLUG}` workspace is registered in this control plane, so "
            "the shared block library was never opened — this is not a statement about what "
            "the library contains",
        )

    root = resolve_workspace_root(workspace)
    if not root.is_dir():
        # Distinguished from the absent row by its LEG: the row exists, so the
        # operator's problem is the path and not the registration, and the two
        # name different fixes.
        return _could_not_look(
            RetrievalEmptiness.STORE_UNAVAILABLE,
            MemoryStoreState.ERRORED,
            f"the `{LIBRARY_WORKSPACE_SLUG}` workspace is registered at {root}, which is not "
            "a directory on this machine",
        )

    kit = root / KIT_SUBDIR if KIT_SUBDIR else root
    try:
        entries = build_catalog(kit)
    except Exception as exc:  # noqa: BLE001 - every failure is a REPORTED failure (see docstring)
        logger.warning("the block catalog at %s could not be read: %s", kit, exc)
        return _could_not_look(
            RetrievalEmptiness.STORE_UNAVAILABLE,
            MemoryStoreState.ERRORED,
            f"the shared block library at {kit} could not be read: {exc}",
        )

    matched = _narrow(entries, query)
    emptiness = (
        RetrievalEmptiness.MATCHED
        if matched or not _WORD.findall(query)
        else RetrievalEmptiness.NO_OVERLAP
    )
    return {
        "entries": matched,
        "basis": RetrievalBasis(
            corpus_total=len(entries),
            scanned=len(entries),
            not_examined=0,
            legs={LIBRARY_LEG: MemoryStoreState.READ},
            emptiness=emptiness,
        ),
        "reason": "",
    }


def catalog_was_read(reply: dict[str, Any]) -> bool:
    """Whether ``reply`` rests on a library that was actually opened.

    The question a consumer must ask before treating an absent name as absent.
    A reader that skips it reports every component as unresolvable for a library
    nobody could open — this module's own defect reproduced one layer up.
    """
    return reply["basis"].legs.get(LIBRARY_LEG) is MemoryStoreState.READ


def _narrow(entries: list[BlockEntry], query: str) -> list[BlockEntry]:
    """``entries`` whose `covers` share a whole word with ``query``.

    By WORD and never by substring, and never by stem: "page numbers" must not
    match an entry covering "numbered list", because a false 'it already exists'
    costs the time to read the wrong block AND still ends in writing the right
    one. By word and not by exact string either — an agent asking for a "dialog"
    must find the entry covering "confirm dialog".
    """
    asked = {word.lower() for word in _WORD.findall(query)}
    if not asked:
        return list(entries)
    return [entry for entry in entries if asked & _covered_words(entry)]


def _covered_words(entry: BlockEntry) -> set[str]:
    return {word.lower() for term in entry.covers for word in _WORD.findall(term)}


def _could_not_look(
    emptiness: RetrievalEmptiness, leg: MemoryStoreState, reason: str
) -> dict[str, Any]:
    """A read that did not happen, reported as one.

    `corpus_total` is 0 because nothing was read, which is what distinguishes
    this from the honest empty: a `NO_OVERLAP` reply says the library was read
    and holds N blocks, none of which answer the ask.
    """
    return {
        "entries": [],
        "basis": RetrievalBasis(
            corpus_total=0,
            scanned=0,
            not_examined=0,
            legs={LIBRARY_LEG: leg},
            emptiness=emptiness,
        ),
        "reason": reason,
    }
