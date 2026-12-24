"""Stable ids for a ticket's acceptance criteria.

Criteria are stored as text (`acceptance_criteria_json`), and everything that
reads them reads text. Their ids live beside them in `criterion_ids_json`, the
same length and order, and only `db.criterion_id_guard` writes that column, at
flush, from what the writer stored. So no writer can forget them.

A criterion whose text is unchanged keeps its id, wherever it moved in the
list. A new or reworded one gets a new id, unless the writer said which id it
carries (`carry_ids`), which is how an editor that sends ids back keeps a
reworded criterion's identity.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from uuid import uuid4

from loregarden.core.json_payload import as_list
from loregarden.models.domain import Ticket
from sqlalchemy import inspect

#: Where `carry_ids` leaves a writer's vouched ids for the guard: the instance's
#: own SQLAlchemy state, so they live and die with the object and never reach a row.
_CARRIED = "criterion_ids_carried"


def new_id() -> str:
    return uuid4().hex[:12]


def load_ids(raw: str | None) -> list[str]:
    """Read ``criterion_ids_json``; blank is none. A corrupt value raises."""
    if not raw or not raw.strip():
        return []
    parsed = as_list(json.loads(raw))
    if parsed is None:
        raise ValueError(f"criterion_ids_json is not a JSON array: {raw[:80]!r}")
    return [str(item) for item in parsed]


def assign_ids(
    texts: Sequence[str],
    *,
    before_texts: Sequence[str],
    before_ids: Sequence[str],
    carried: Sequence[str | None] = (),
) -> list[str]:
    """The ids for ``texts``, keeping each unchanged criterion's id from before.

    ``carried`` is an id per position the writer vouched for (an editor sending
    a reworded criterion back with its id). Honoured only when the id was the
    ticket's and nothing earlier in the list took it.
    """
    known = set(before_ids)
    pairs = (
        zip(before_texts, before_ids, strict=False) if len(before_ids) == len(before_texts) else ()
    )
    by_text: dict[str, list[str]] = defaultdict(list)
    for text, cid in pairs:
        by_text[text].append(cid)
    used: set[str] = set()
    ids: list[str] = []
    for index, text in enumerate(texts):
        vouched = carried[index] if index < len(carried) else None
        if vouched and vouched in known and vouched not in used:
            cid = vouched
        else:
            cid = next((c for c in by_text.get(text, []) if c not in used), "") or new_id()
        used.add(cid)
        ids.append(cid)
    return ids


def criteria_with_ids(texts: Sequence[str], ids: Sequence[str]) -> list[tuple[str, str]]:
    """``(id, text)`` per criterion. The lists are kept equal by the guard; a
    mismatch is a row the guard has not yet flushed, and raises."""
    if len(texts) != len(ids):
        raise ValueError(
            f"{len(texts)} criteria but {len(ids)} criterion ids; the ticket was not flushed "
            "through criterion_id_guard"
        )
    return list(zip(ids, texts, strict=True))


def ids_for_normalized(texts: Sequence[str], ids: Sequence[str | None]) -> list[str | None]:
    """The id sent with each criterion, kept for the criteria `normalize_criteria` keeps.

    An editor sends its rows as written, blanks included, each beside the id it
    was read with ("" or None for a new row). Dropping a blank row drops its id
    with it, so the ids stay beside the texts they came with. A count that does
    not match the criteria sent is a writer pairing them wrong, and raises.
    """
    if len(ids) != len(texts):
        raise ValueError(
            f"acceptance_criterion_ids has {len(ids)} entries for {len(texts)} acceptance "
            'criteria; send one id per criterion, in the same order ("" for a new one)'
        )
    return [(cid or None) for text, cid in zip(texts, ids, strict=True) if text.strip()]


def carry_ids(ticket: Ticket, ids: Sequence[str | None]) -> None:
    """Vouch for the id each criterion position carries, for the next flush.

    For a writer that knows identity the text cannot show: an editor sending a
    reworded criterion back with its id. ``None`` at a position means a new one.
    """
    inspect(ticket).info[_CARRIED] = list(ids)


def take_carried_ids(ticket: Ticket) -> list[str | None]:
    """The vouched ids, consumed: they speak for one write."""
    return list(inspect(ticket).info.pop(_CARRIED, []))
