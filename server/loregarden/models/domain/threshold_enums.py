"""Vocabulary for the threshold registry and its scanner (lg-code-knowledge-1354).

Its own module rather than a corner of `enums`, following the
`symbol_map_enums` / `code_signal_enums` precedent. Two closed sets, and the
member both of them exist for is `NOT_EVALUATED`.

A watchdog that has not run and one that ran and found nothing wrong are
different facts with different remedies, so they are different members. Neither
vocabulary has a falsy member: `if outcome:` must never be the same question as
"did the check pass", because that is exactly how a 'not evaluated' spelled
`""` or `0` becomes an 'evaluated and false'.

Every member states its REMEDY, through `.remedy`. Python has no per-member
docstring, so the remedy is a property backed by a mapping that must be total
over the enum; `test_threshold_registry.py::test_every_member_docstrings_its_remedy`
reads it and additionally requires the remedies pairwise distinct, because five
dispositions sharing one remedy is the shape this vocabulary exists to refuse.
"""

from __future__ import annotations

from enum import StrEnum


class ProvenanceKind(StrEnum):
    """Why a threshold's value is the value it is.

    `NOT_EVALUATED` is the honest third value: nobody justified this number.
    It is strictly better than a reason invented at the keyboard, which is the
    one outcome worse than admitting the gap and is undetectable by any test.
    """

    #: Someone else's number, with a link to where they set it.
    EXTERNAL_SOURCE = "external_source"
    #: Measured against this tree, with the measurement and its date.
    MEASURED = "measured"
    #: Chosen deliberately, with the reason written down.
    REASONED = "reasoned"
    #: Nobody justified it. Not a gap in the row — the row's honest content.
    NOT_EVALUATED = "not_evaluated"

    @property
    def remedy(self) -> str:
        """What to do about a row carrying this provenance."""
        return _PROVENANCE_REMEDIES[self]


class ResolutionOutcome(StrEnum):
    """What happened when a quoted number was checked against the code.

    Five dispositions, and only two of them are failures. `UNENFORCED` and
    `NOT_EVALUATED` are the two that a four-member vocabulary has to fake: the
    first by inventing a constant, the second by letting a quote nobody checked
    be counted as checked.
    """

    #: Checked against the live constant and matched.
    RESOLVED = "resolved"
    #: Checked and disagreed: the document says one number, the code another.
    MISMATCHED = "mismatched"
    #: Nothing is behind it — no row at all, or a locator that stopped resolving.
    NO_CONSTANT = "no_constant"
    #: Threshold-shaped, registered with its provenance, and enforced by no
    #: constant in this tree. A recorded decision, never a pass and never a fail.
    UNENFORCED = "unenforced"
    #: Nothing checked this quote. A different fact from RESOLVED, with a
    #: different remedy: this one needs the scanner widened.
    NOT_EVALUATED = "not_evaluated"

    @property
    def remedy(self) -> str:
        """What to do about a quote with this outcome."""
        return _OUTCOME_REMEDIES[self]


_PROVENANCE_REMEDIES: dict[ProvenanceKind, str] = {
    ProvenanceKind.EXTERNAL_SOURCE: (
        "Follow the row's source_url and check the number is still what that source sets."
    ),
    ProvenanceKind.MEASURED: (
        "Re-measure against this tree and re-date the measurement; a stale one reads as current."
    ),
    ProvenanceKind.REASONED: (
        "Read the row's reason and decide whether it still holds before changing the value."
    ),
    ProvenanceKind.NOT_EVALUATED: (
        "Nobody justified this number. Evaluate it and record a reason, a measurement or a "
        "source — do not invent one to fill the cell."
    ),
}

_OUTCOME_REMEDIES: dict[ResolutionOutcome, str] = {
    ResolutionOutcome.RESOLVED: "Nothing. The check ran and the document agrees with the code.",
    ResolutionOutcome.MISMATCHED: (
        "Re-run `python scripts/generate_threshold_docs.py`, or fix the prose: the document "
        "is telling an agent a number the code does not enforce."
    ),
    ResolutionOutcome.NO_CONSTANT: (
        "Register the number in `services/thresholds/registry.py`, or repoint the row's "
        "locator at the constant it was renamed to."
    ),
    ResolutionOutcome.UNENFORCED: (
        "Leave it, or give the number a constant to live in. The row records that no code "
        "enforces it, which is the fact a reader needs."
    ),
    ResolutionOutcome.NOT_EVALUATED: (
        "The check has not run on this quote. Widen the scanner, or move the number into a "
        "document the table covers — do not read this as 'checked and fine'."
    ),
}

assert set(_PROVENANCE_REMEDIES) == set(ProvenanceKind)
assert set(_OUTCOME_REMEDIES) == set(ResolutionOutcome)

__all__ = ["ProvenanceKind", "ResolutionOutcome"]
