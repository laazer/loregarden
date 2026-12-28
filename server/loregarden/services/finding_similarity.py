"""How alike two tickets read: TF-IDF cosine over their titles and descriptions.

Pure, so the threshold can be measured against real findings without a database.
Measured on the 305 findings filed by 2026-12-17: for each of the 13 later
copies of seven known duplicate families, this ranked an earlier copy first.
Title-only scoring ranked 7 of them first, and code identifiers alone 5.

The title counts `TITLE_WEIGHT` times because it is the finding's claim; the
description is cut at `DESCRIPTION_CHARS` so a long write-up does not outweigh
a short precise one by its length (the reason `term_overlap` caps bodies too).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable

from loregarden.services.term_overlap import term_sequence

TITLE_WEIGHT = 3
DESCRIPTION_CHARS = 2000

Vector = dict[str, float]


def term_bag(title: str, description: str) -> Counter[str]:
    bag = Counter(term_sequence(title))
    for term in bag:
        bag[term] *= TITLE_WEIGHT
    bag.update(term_sequence((description or "")[:DESCRIPTION_CHARS]))
    return bag


class SimilarityIndex:
    """A set of documents, scored against a query by cosine over TF-IDF weights.

    The IDF counts the query as a document too, so a term only the query has is
    rare rather than unseen.
    """

    def __init__(self, documents: Iterable[tuple[str, str, str]]) -> None:
        self._bags = {key: term_bag(title, description) for key, title, description in documents}
        self._frequency: Counter[str] = Counter()
        for bag in self._bags.values():
            self._frequency.update(bag.keys())

    def _vector(self, bag: Counter[str], total: int, extra: Counter[str]) -> Vector:
        # Clamped at zero: in a small pool a term in nearly every document would
        # otherwise weigh negative, and two negatives multiply into agreement.
        weights = {
            term: count * max(0.0, math.log(total / (1 + self._frequency[term] + extra[term])))
            for term, count in bag.items()
        }
        norm = math.sqrt(sum(w * w for w in weights.values())) or 1.0
        return {term: w / norm for term, w in weights.items()}

    def nearest(self, title: str, description: str, *, limit: int) -> list[tuple[float, str]]:
        """The ``limit`` best-scoring documents for this query, best first, ties by key."""
        query = term_bag(title, description)
        total = len(self._bags) + 1
        extra = Counter(query.keys())
        wanted = self._vector(query, total, extra)
        scored = []
        for key, bag in self._bags.items():
            vector = self._vector(bag, total, extra)
            score = sum(w * vector.get(term, 0.0) for term, w in wanted.items())
            if score > 0:
                scored.append((score, key))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        return scored[:limit]
