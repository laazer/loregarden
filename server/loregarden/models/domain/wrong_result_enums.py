"""The two closed vocabularies the wrong-result instrument is read through.

`DiscoveredBy` is how a correctness defect in completed work was actually
found; `OutcomeReading` is the one word the initiative's Outcome band prints
over its own arithmetic. Here rather than beside the service because
`wrong_result_tables` stores the first and `initiative_schemas` carries the
second, and models do not import services.

Three properties of this module are load-bearing, and all three are asserted:

* **`unclassified` is LAST in `DiscoveredBy`.** It is the escape hatch, and a
  vocabulary whose escape sits in the middle reads as one answer among equals.
* **Whether a check could have caught the defect is NOT a member.** The same
  discovery route can be either answer, so it is carried as its own boolean
  (`WrongResult.could_a_check_have_caught_it`). Encoding it here would make
  `discovered_by` answer two questions at once, and the day one answer changes
  the other would move with it.
* **`OutcomeReading` has exactly three members and no default.** The members
  ARE the three words the panel renders, so a fourth needs a fourth word
  decided with it. Added without one, the panel renders an enum value at an
  operator — or falls through to a default nobody chose, which is the
  unfalsifiable signal this whole ticket exists to replace.

`FrictionRole` (`models/domain/friction_enums.py`) is the EFFORT twin on a
person-role axis, and `InterventionCause` the derived twin on a
why-did-the-plane-pause axis. No member is shared, borrowed or added across the
three: `services/wrong_result/__init__.py` has the argument.
"""

from __future__ import annotations

from enum import StrEnum


class DiscoveredBy(StrEnum):
    """How the defect was actually found. Exactly six, `unclassified` last.

    Not "how it could have been found" — `could_a_check_have_caught_it` is that
    question, and it is a separate boolean precisely because every one of these
    routes can carry either answer.
    """

    #: A later ticket on the same tree hit it and traced it back.
    LATER_TICKET = "later_ticket"
    #: A person used the thing and it did not do what it claimed.
    PERSON_USED_IT = "person_used_it"
    #: A test written later — for this or for anything else — caught it.
    LATER_TEST = "later_test"
    #: Found while reviewing other work that happened to read this code.
    REVIEW_OF_OTHER_WORK = "review_of_other_work"
    #: It reached something real and failed there.
    PRODUCTION = "production"
    #: Recorded, but none of the five describes it. A SUCCESSFUL filing, listed
    #: so the set can be revised — mirroring `FrictionRole.UNCLASSIFIED`.
    UNCLASSIFIED = "unclassified"


class OutcomeReading(StrEnum):
    """Whether a falling friction count is progress or abandonment.

    Exactly three members, no default, and no fourth. Each is one word the
    Outcome band prints, and the band never prints it without the counts that
    produced it:

    * `progress` — "Progress"
    * `may_be_measuring_abandonment` — "May be measuring abandonment"
    * `not_enough_data` — "Not enough data"
    """

    #: Effort held or rose, or it fell while every outcome signal improved.
    PROGRESS = "progress"
    #: Effort FELL and the outcome signal is flat or worse. The reading the
    #: dogfood log could not produce, which is why the instrument exists.
    MAY_BE_MEASURING_ABANDONMENT = "may_be_measuring_abandonment"
    #: Nothing recorded in one of the two windows, so no difference can be
    #: read at all. Never `progress`: a zero numerator with nothing behind it
    #: is the absence of a signal, not the presence of a good one.
    NOT_ENOUGH_DATA = "not_enough_data"


__all__ = ["DiscoveredBy", "OutcomeReading"]
