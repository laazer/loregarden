"""Where an initiative's appetite came from.

Its own module rather than ``enums.py``, which sits at the size cap — the same
reason ``work_kinds.py`` exists.

The member that matters is ``REPLAN_REVIEW``. An appetite is free to change
while no baseline exists; once one does it is frozen, and this enum is how the
one caller allowed to move it afterwards says so. That caller is
``lg-scope-control-2855``'s replan review, which this ticket does not ship — it
ships the refusal and the member the review will pass, so the member exists
before the thing that passes it.
"""

from __future__ import annotations

from enum import StrEnum


class AppetiteSource(StrEnum):
    """Who set an appetite version, and therefore whether a frozen one accepts it."""

    #: Written when the initiative was established — version 1's usual source.
    ESTABLISHED = "established"
    #: An operator's edit, which is free only while no baseline exists.
    OPERATOR_EDIT = "operator_edit"
    #: The one source a frozen appetite accepts (`lg-scope-control-2855`).
    REPLAN_REVIEW = "replan_review"


__all__ = ["AppetiteSource"]
