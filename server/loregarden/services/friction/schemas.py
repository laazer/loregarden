"""One friction record, and everything refused on its shape alone.

Shaped on `services.fix_coverage` and `services.asserted_not_proven.schemas`: a
Pydantic v2 model with `extra="forbid"`, `str_strip_whitespace=True`, one line
per field, and the substance floors IMPORTED from `fix_coverage` (`MIN_ANSWER`,
`MIN_WAIVER`) rather than restated. Three records now share those floors, so
what counts as an answer cannot drift between them — and "not a placeholder" is
`fix_coverage._answered`, the length floor plus a refused leading `<`, which is
the shape a prompt's own template leaves behind.

What is refused here is shape only. Resolution — does `proposed_owner_workspace`
name a real workspace, does `ticket_id` name a real ticket — needs a session and
lives in `record`. Both refusals exist, or one of them is the only one anyone
relies on.

**The one inversion this module must not make.** A record missing its
`outside_judge` or its `improvement_metric` is REPORTED, never refused: the
write succeeds, stores the record exactly as filed, and the loop appears in the
roll-up's `incomplete` list instead of as a row. Refusing it would lose exactly
the signal the ticket exists to collect, so actionability is computed
(`answers_missing`) and never validated.

`role=unclassified` is exempt from the later-exit justification and may name any
exit: a role that exists to say "none of the six fits" has no settled ladder,
and cannot owe a reason against one it does not have.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain.friction_enums import ALLOWED_EXITS, FrictionExit, FrictionRole
from loregarden.services import fix_coverage
from loregarden.services.fix_coverage import MIN_ANSWER, MIN_WAIVER
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

#: The two vocabularies as plain values, for the before-validators' membership
#: test. Tuples, not sets: an unhashable value where a role belongs must reach
#: the refusal that names the accepted values, not raise from hashing.
_ROLE_VALUES = tuple(member.value for member in FrictionRole)
_EXIT_VALUES = tuple(member.value for member in FrictionExit)


def normalize_loop(loop: str) -> str:
    """The loop name as its identity is taken from: whitespace, and nothing else.

    Runs collapsed and ends stripped. Case and punctuation are SIGNIFICANT, so
    "the reaper keeps dirty checkouts" and "The reaper keeps dirty checkouts!"
    are two loops. A folding, stemming or fuzzy key merges unrelated loops and
    the first write always looks right; an over-counted loop is visible to the
    operator and an under-counted one is not.
    """
    return " ".join(loop.split())


def _named_values(enum_cls: type[FrictionRole] | type[FrictionExit]) -> str:
    return ", ".join(member.value for member in enum_cls)


class FrictionRecord(BaseModel):
    """What an agent files. Validated identically on every transport.

    The operation's own `Call` subclasses this to add the ticket and the run, so
    a refusal an agent meets and a refusal `parse_friction` raises are the same
    refusal rather than two implementations of one rule.
    """

    #: `use_attribute_docstrings`: the prose below is what the MCP tool's
    #: generated schema advertises, so a field's existence and its meaning are
    #: written in one place.
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, use_attribute_docstrings=True
    )

    loop: str
    """What keeps happening, as one sentence. THIS is the record's identity:
    two filings merge iff this string matches after whitespace normalization."""
    role: FrictionRole
    """The role the person was forced into. `unclassified` when none of the six
    fits — a successful filing, and the signal to revise the set."""
    what_was_manual: str
    """What the person actually did by hand, this time."""
    should_the_system_have_handled_it: bool
    """Whether the system should have handled it without a person."""
    proposed_exit: FrictionExit
    """The kind of fix proposed to close the loop. Must be allowed for `role`,
    and owes `why_not_earlier` unless it is the cheapest one allowed."""
    why_not_earlier: str = ""
    """Why a cheaper exit on this role's ladder could not have held the loop.
    Required for any exit that is not the cheapest allowed one."""
    outside_judge: str = ""
    """What besides the agent and the person can judge the result. Missing is
    REPORTED, never refused — the record is filed as not actionable."""
    improvement_metric: str = ""
    """Which number would show the loop got better. Named, never measured.
    Missing is REPORTED, never refused."""
    proposed_owner_workspace: str
    """The slug of the workspace that owns the FIX. Must name a real workspace;
    it need not be the workspace of the ticket this was filed on."""

    @field_validator("role", mode="before")
    @classmethod
    def _a_known_role(cls, value: Any) -> Any:
        """Name the closed vocabulary, not just the refusal.

        An agent handed a bare validation error cannot see the set it missed,
        which is how the next filing becomes `unclassified` for the wrong reason.

        Membership is tested against a TUPLE rather than a set: a caller that
        sent a list or an object where a role belongs is a refusal to word, not
        a `TypeError` from hashing it.
        """
        if value in _ROLE_VALUES:
            return value
        raise ValueError(
            f"role {value!r} is not one of the accepted values: {_named_values(FrictionRole)}"
        )

    @field_validator("proposed_exit", mode="before")
    @classmethod
    def _a_known_exit(cls, value: Any) -> Any:
        if value in _EXIT_VALUES:
            return value
        raise ValueError(
            f"proposed_exit {value!r} is not one of the accepted values: "
            f"{_named_values(FrictionExit)}"
        )

    @model_validator(mode="after")
    def _as_the_record_is_read_back(self) -> FrictionRecord:
        # Normalized HERE, before the floor is measured, so whitespace cannot
        # pad a two-word loop name over it — and so the stored `loop` is the
        # same string its `loop_key` was taken from.
        self.loop = normalize_loop(self.loop)
        for name, value in (
            ("loop", self.loop),
            ("what_was_manual", self.what_was_manual),
            ("why_not_earlier", self.why_not_earlier),
            ("outside_judge", self.outside_judge),
            ("improvement_metric", self.improvement_metric),
            ("proposed_owner_workspace", self.proposed_owner_workspace),
        ):
            if "\n" in value:
                raise ValueError(f"{name} is one line; the roll-up reads a field to its line end")
        for name, value in (("loop", self.loop), ("what_was_manual", self.what_was_manual)):
            if not fix_coverage._answered(value, MIN_ANSWER):
                raise ValueError(
                    f"{name} is missing or a placeholder ({MIN_ANSWER}+ characters, "
                    "not opening with '<')"
                )
        if not self.proposed_owner_workspace:
            raise ValueError("proposed_owner_workspace names the workspace that owns the fix")
        self._check_the_ladder()
        return self

    def _check_the_ladder(self) -> None:
        """The exit is allowed for the role, and a later one carries its reason.

        `role=unclassified` is exempt from both halves: `ALLOWED_EXITS` gives it
        the whole ladder, and it owes no justification against a ladder it has
        no settled order for.
        """
        allowed = ALLOWED_EXITS[self.role]
        if self.proposed_exit not in allowed:
            raise ValueError(
                f"proposed_exit {self.proposed_exit.value!r} cannot close role "
                f"{self.role.value!r}; allowed: {', '.join(e.value for e in allowed)}"
            )
        if self.role is FrictionRole.UNCLASSIFIED or self.proposed_exit == allowed[0]:
            return
        if not fix_coverage._answered(self.why_not_earlier, MIN_WAIVER):
            raise ValueError(
                f"proposed_exit {self.proposed_exit.value!r} is not the cheapest exit allowed "
                f"for role {self.role.value!r} ({allowed[0].value!r} is); why_not_earlier needs "
                f"a real reason ({MIN_WAIVER}+ characters, not a placeholder)"
            )

    def answers_missing(self) -> list[str]:
        """Which of the two answers this record does not NAME, in declared order.

        Reported, never refused. A value under the floor ("tbd") or a template
        left in place ("<which number…>") names nothing, and is still stored
        exactly as filed.
        """
        return [
            name
            for name, value in (
                ("outside_judge", self.outside_judge),
                ("improvement_metric", self.improvement_metric),
            )
            if not fix_coverage._answered(value, MIN_ANSWER)
        ]


def later_exits(role: FrictionRole, proposed_exit: FrictionExit) -> list[FrictionExit]:
    """The rest of that role's ladder BEHIND the proposed exit, cheapest first.

    A slice of `ALLOWED_EXITS[role]` AFTER the proposed one — never the whole
    enum, and never including the proposed exit itself. This is what the loop
    row's single signature move renders muted behind its chip, so a slice from
    the proposed exit's own index would repeat the chip, and the whole enum
    would show four muted exits on a role that allows two.

    Takes the two values rather than a record, because the roll-up computes it
    from a stored `FrictionLoop` row and the two must not part.
    """
    allowed = ALLOWED_EXITS[role]
    if proposed_exit not in allowed:
        return []
    return list(allowed[allowed.index(proposed_exit) + 1 :])


def parse_friction(values: dict[str, Any]) -> FrictionRecord:
    """Validate a filing's SHAPE. Pure: no session, no resolution.

    Raises `ValueError` (pydantic's `ValidationError` is one) naming the field
    and, for the two closed vocabularies, the accepted values.
    """
    return FrictionRecord.model_validate(values)
