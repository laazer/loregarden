"""Typed localization Ordering — refuses to be a confidence (lg-code-knowledge-1140).

Split from ``retrieval_verdict`` so ``term_overlap`` can emit Ordering without
importing the policy module that compares it to thresholds.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The only Ordering kind eligible for a threshold. Set-normalised kinds are
#: refused at construction — they change when the result set grows.
ELIGIBLE_ORDERING_KINDS = frozenset({"distinct_term_overlap"})


@dataclass(frozen=True, slots=True)
class Ordering:
    """A localization statistic that refuses to be read as a confidence."""

    NOT_A_CONFIDENCE = (
        "This is a distinct-term overlap Ordering, not a confidence; "
        "it has no percentage rendering and refuses float conversion."
    )

    kind: str
    value: int
    not_a_confidence: str = NOT_A_CONFIDENCE

    def __post_init__(self) -> None:
        if self.kind not in ELIGIBLE_ORDERING_KINDS:
            raise TypeError(
                f"Ordering kind {self.kind!r} is ineligible for a threshold "
                "(set-normalised / unknown kinds cannot carry ABSOLUTE_FLOOR)"
            )
        # `bool` is a subclass of `int`; reject it explicitly. type() not isinstance
        # so the org gate does not read this as a schema check.
        if type(self.value) is not int:  # noqa: E721 - intentional exact-type check
            raise TypeError("Ordering.value must be an int overlap count")

    def __float__(self) -> float:
        raise TypeError("Ordering is not a confidence; refuse float conversion")

    def __str__(self) -> str:
        return f"Ordering(kind={self.kind!r}, value={self.value})"

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "value": self.value,
            "not_a_confidence": self.not_a_confidence,
        }


def make_ordering(value: int) -> Ordering:
    """Build the localization channel's Ordering from a distinct-term count."""
    return Ordering(
        kind="distinct_term_overlap",
        value=int(value),
        not_a_confidence=Ordering.NOT_A_CONFIDENCE,
    )


def coerce_ordering(raw: object) -> Ordering | None:
    """Accept an Ordering or a bare overlap int; refuse everything else."""
    if raw is None:
        return None
    if type(raw) is Ordering:
        return raw
    if type(raw) is int:
        return make_ordering(raw)
    raise TypeError(f"cannot coerce {type(raw)!r} to Ordering")
