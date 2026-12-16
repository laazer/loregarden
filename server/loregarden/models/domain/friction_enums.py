"""The two closed vocabularies a friction record is filed against.

`FrictionRole` is the role a person was forced into; `FrictionExit` is the kind
of fix that could close the loop. Here rather than beside the service because
`friction_tables` stores both, and models do not import services.

Two properties of this module are load-bearing, and both are asserted:

* **`FrictionExit`'s DECLARATION ORDER is the ranking.** Cheapest first, and
  there is no `rank` column anywhere — a second answer to one order is how the
  ranked chip on a loop row comes to name an exit that is not the cheapest.
* **`ALLOWED_EXITS` is data, not a rule.** Which exits may close which role is
  a judgement (spec `b2c65b12`, confidence 0.7), so it is one table a reviewer
  can argue with as a one-line change rather than a redesign. It is a
  `MappingProxyType` — the shape `artifact_kind_owners` already uses — because
  a plain dict lets any importer rewrite the ladder for the whole process.

The intervention ledger (`models/domain/intervention_enums.py`) is the DERIVED
twin on a why-did-the-plane-paused axis, computed from approvals and blocks.
No `InterventionCause` member is one of these roles, and none is added:
`services/friction/__init__.py` has the argument.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType


class FrictionRole(StrEnum):
    """The role a person was forced into. Exactly seven, `unclassified` last."""

    #: Re-ran something that had already run, by hand.
    RETRY = "retry"
    #: Judged an output the system could not judge for itself.
    JUDGE = "judge"
    #: Approved a step that needed no judgement, only a click.
    APPROVE = "approve"
    #: Carried context from one place to another by copying it.
    CARRY_CONTEXT = "carry_context"
    #: Started something by hand that should have started itself.
    TRIGGER_BY_HAND = "trigger_by_hand"
    #: Did the work in place of a capability that does not exist yet.
    STAND_IN = "stand_in"
    #: Recorded, but none of the six describes it. A SUCCESSFUL write, listed
    #: so the set can be revised — mirroring `InterventionCause.UNCLASSIFIED`.
    UNCLASSIFIED = "unclassified"


class FrictionExit(StrEnum):
    """The kinds of fix that can close a loop, CHEAPEST FIRST.

    The order of these members is the ranking. Nothing stores a rank, and
    `ALLOWED_EXITS[role][0]` is "the first exit that could have held it".
    """

    #: Delete a rule that no longer applies; the cheapest fix is less of something.
    DELETE_STALE_RULE = "delete_stale_rule"
    #: Change the artifact nearest the loop — the prompt, the skill, the doc.
    CHANGE_NEAREST_ARTIFACT = "change_nearest_artifact"
    #: A check a machine can make, so nobody has to look.
    MECHANICAL_CHECK = "mechanical_check"
    #: A new skill: a procedure an agent can follow that it could not before.
    NEW_SKILL = "new_skill"
    #: Something fires by itself where a person was pressing the button.
    AUTOMATIC_TRIGGER = "automatic_trigger"
    #: A rule that binds everywhere; broad, and therefore expensive to get wrong.
    GLOBAL_RULE = "global_rule"
    #: The last resort: tell the person. It closes nothing on its own.
    ADVISE_PERSON = "advise_person"


def _ladder(*exits: FrictionExit) -> tuple[FrictionExit, ...]:
    """The exits in LADDER order, whatever order the row names them in.

    The rows below read as judgements about one role; sorting here is what
    keeps "cheapest-first" a property of `FrictionExit` rather than of how
    carefully each row was typed.
    """
    order = list(FrictionExit)
    return tuple(sorted(set(exits), key=order.index))


#: Which exits may close which role. One table, argued as data.
#:
#: Every role is present and every tuple is non-empty: a role with no ladder
#: could never be filed at all. `unclassified` allows the whole ladder, because
#: a role that exists to say "no role fits" has no settled ladder to narrow.
ALLOWED_EXITS: Mapping[FrictionRole, tuple[FrictionExit, ...]] = MappingProxyType(
    {
        # A rerun is the machine's to notice: a check sees the repeat, a trigger
        # does it, and in the limit you tell the person it will keep happening.
        FrictionRole.RETRY: _ladder(
            FrictionExit.MECHANICAL_CHECK,
            FrictionExit.AUTOMATIC_TRIGGER,
            FrictionExit.ADVISE_PERSON,
        ),
        # Judgement is cheapest to remove by deleting the thing being judged, or
        # by making the judgement mechanical; a skill can carry the rest.
        FrictionRole.JUDGE: _ladder(
            FrictionExit.DELETE_STALE_RULE,
            FrictionExit.CHANGE_NEAREST_ARTIFACT,
            FrictionExit.MECHANICAL_CHECK,
            FrictionExit.NEW_SKILL,
            FrictionExit.ADVISE_PERSON,
        ),
        # A click that needed no judgement is usually a stale rule, and at worst
        # a rule that should bind everywhere instead of asking each time.
        FrictionRole.APPROVE: _ladder(
            FrictionExit.DELETE_STALE_RULE,
            FrictionExit.MECHANICAL_CHECK,
            FrictionExit.GLOBAL_RULE,
            FrictionExit.ADVISE_PERSON,
        ),
        # Carried context belongs in the artifact it was carried between.
        FrictionRole.CARRY_CONTEXT: _ladder(
            FrictionExit.CHANGE_NEAREST_ARTIFACT,
            FrictionExit.MECHANICAL_CHECK,
            FrictionExit.NEW_SKILL,
            FrictionExit.AUTOMATIC_TRIGGER,
            FrictionExit.ADVISE_PERSON,
        ),
        # Pressing a button by hand is what an automatic trigger is for.
        FrictionRole.TRIGGER_BY_HAND: _ladder(
            FrictionExit.CHANGE_NEAREST_ARTIFACT,
            FrictionExit.AUTOMATIC_TRIGGER,
            FrictionExit.GLOBAL_RULE,
            FrictionExit.ADVISE_PERSON,
        ),
        # Standing in for a missing capability is the expensive end by
        # construction: there is nothing stale to delete.
        FrictionRole.STAND_IN: _ladder(
            FrictionExit.NEW_SKILL,
            FrictionExit.AUTOMATIC_TRIGGER,
            FrictionExit.GLOBAL_RULE,
            FrictionExit.ADVISE_PERSON,
        ),
        FrictionRole.UNCLASSIFIED: tuple(FrictionExit),
    }
)

__all__ = ["ALLOWED_EXITS", "FrictionExit", "FrictionRole"]
