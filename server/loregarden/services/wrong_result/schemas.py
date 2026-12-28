"""One wrong result, and everything refused on its shape alone.

Shaped on `services.friction.schemas`: a Pydantic v2 model with
`extra="forbid"`, `str_strip_whitespace=True`, one line per field, and the
substance floor IMPORTED from `fix_coverage` rather than restated. Four records
now share that floor, so what counts as an answer cannot drift between them —
and "not a placeholder" is `fix_coverage._answered`, the length floor plus a
refused leading `<`, which is the shape a prompt's own template leaves behind.

What is refused here is SHAPE only. Resolution — does `criterion` name one the
ticket really carries, does `ticket_id` name a real ticket — needs a session and
lives in `record`. Both refusals exist, or one of them is the only one anyone
relies on.

**Two inversions this module must not make.**

1. **A BLANK `criterion` is ACCEPTED**, and defaults to blank when the key is
   omitted. A defect no criterion covered is the exact case the instrument was
   written for: CLAUDE.md records ticket 546 meeting all four of its criteria
   and then running three further implement rounds on real defects no criterion
   covered. Refusing the blank would make the instrument refuse the only
   finding shape the ticket exists for, and every other rule here would still
   hold. Naming a criterion the ticket does NOT have is the refusal, and it is
   in `record`, because only a session can tell the two apart.
2. **`completed_by` owes no substance floor.** It is a closed spelling, not
   prose: `operator` is eight characters and `MIN_ANSWER` is ten, so a floor
   copied onto that field refuses a value acceptance criterion 2 pins as legal.
   The floor belongs on `what_was_wrong` and `how_discovered`, which are prose,
   and the natural edit is to apply it to all three.
"""

from __future__ import annotations

import re
from typing import Any

from loregarden.models.domain.wrong_result_enums import DiscoveredBy
from loregarden.services import fix_coverage
from loregarden.services.fix_coverage import MIN_ANSWER
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

#: The discovery vocabulary as plain values, for the before-validator's
#: membership test. A TUPLE, not a set: a caller that sent a list where a
#: member belongs is a refusal to word, not a `TypeError` from hashing it.
_DISCOVERED_BY_VALUES = tuple(member.value for member in DiscoveredBy)

#: `CriterionSettlement.settled_by`'s three spellings, verbatim.
_SETTLED_BY_ACTORS = ("operator", "control_plane")
#: `run:<run_code>` with a code actually present. `run:` alone and a capitalised
#: `RUN:` both look like the pinned shape and neither matches a stored
#: `settled_by`, so neither is accepted.
_SETTLED_BY_RUN = re.compile(r"^run:[A-Za-z0-9_.-]+$")


def normalize_statement(statement: str) -> str:
    """The statement as its identity is taken from: whitespace, and nothing else.

    Runs collapsed and ends stripped. Case and punctuation are SIGNIFICANT, so
    "the suite exited 0 after collecting no tests" and "The suite exited 0 after
    collecting no tests." are two defects. A folding, stemming or fuzzy key
    merges unrelated defects and the first write always looks right; the count
    then lies DOWNWARD, and an over-counted defect is visible to the operator
    while an under-counted one is not.
    """
    return " ".join(statement.split())


class WrongResultRecord(BaseModel):
    """What an agent files. Validated identically on every transport.

    The operation's own `Call` subclasses this to add the ticket and the run, so
    a refusal an agent meets and a refusal `parse_wrong_result` raises are the
    same refusal rather than two implementations of one rule.
    """

    #: `use_attribute_docstrings`: the prose below is what the MCP tool's
    #: generated schema advertises, so a field's existence and its meaning are
    #: written in one place. It must stay a SOURCE LITERAL — interpolating a
    #: constant leaves the description silently empty, which tells the agent the
    #: field exists and nothing about what goes in it.
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, use_attribute_docstrings=True
    )

    what_was_wrong: str
    """The defect as one sentence. THIS is the record's identity within its
    ticket: two filings merge iff this string matches after whitespace
    normalization."""
    completed_by: str
    """What completed the work, in CriterionSettlement.settled_by's spelling
    verbatim: `run:<run_code>`, `operator` or `control_plane`."""
    criterion: str = ""
    """The ticket's own criterion text this work claimed to satisfy. BLANK when
    no criterion covered the defect — accepted, never refused, and counted as
    uncovered. Naming a criterion the ticket does not have is refused."""
    discovered_by: DiscoveredBy
    """How the defect was actually found. `unclassified` when none of the five
    fits — a successful filing, and the signal to revise the set."""
    how_discovered: str = ""
    """One line of prose: how it was actually found, beside the route above."""
    could_a_check_have_caught_it: bool = False
    """Whether a check in the pipeline could have caught it. Its own answer:
    the same discovery route can carry either."""

    @field_validator("discovered_by", mode="before")
    @classmethod
    def _a_known_route(cls, value: Any) -> Any:
        """Name the closed vocabulary, not just the refusal.

        An agent handed a bare validation error cannot see the set it missed,
        which is how the next filing becomes `unclassified` for the wrong reason.
        """
        if value in _DISCOVERED_BY_VALUES:
            return value
        raise ValueError(
            f"discovered_by {value!r} is not one of the accepted values: "
            f"{', '.join(_DISCOVERED_BY_VALUES)}"
        )

    @model_validator(mode="after")
    def _as_the_record_is_read_back(self) -> WrongResultRecord:
        # Normalized HERE, before the floor is measured, so whitespace cannot
        # pad a two-word statement over it — and so the stored `what_was_wrong`
        # is the same string its `result_key` was taken from.
        self.what_was_wrong = normalize_statement(self.what_was_wrong)
        for name, value in (
            ("what_was_wrong", self.what_was_wrong),
            ("completed_by", self.completed_by),
            ("how_discovered", self.how_discovered),
            ("criterion", self.criterion),
        ):
            if "\n" in value:
                raise ValueError(f"{name} is one line; the panel reads a field to its line end")
        for name, value in (
            ("what_was_wrong", self.what_was_wrong),
            ("how_discovered", self.how_discovered),
        ):
            if not fix_coverage._answered(value, MIN_ANSWER):
                raise ValueError(
                    f"{name} is missing or a placeholder ({MIN_ANSWER}+ characters, "
                    "not opening with '<')"
                )
        self._check_the_completing_actor()
        return self

    def _check_the_completing_actor(self) -> None:
        """`completed_by` is one of three spellings, and owes no substance floor.

        A fourth spelling cannot be joined to a settlement at all, which is the
        whole point of pinning it: the record names the criterion a ticket
        claimed to satisfy, and the settlement that claimed it is reached
        through this string.
        """
        if self.completed_by in _SETTLED_BY_ACTORS:
            return
        if _SETTLED_BY_RUN.match(self.completed_by):
            return
        raise ValueError(
            f"completed_by {self.completed_by!r} is not one of CriterionSettlement.settled_by's "
            f"spellings: 'run:<run_code>', {', '.join(repr(a) for a in _SETTLED_BY_ACTORS)}"
        )

    @property
    def uncovered_by_any_criterion(self) -> bool:
        """Whether NO criterion covered this defect. One rule, every reader."""
        return not self.criterion


def parse_wrong_result(values: dict[str, Any]) -> WrongResultRecord:
    """Validate a filing's SHAPE. Pure: no session, no resolution.

    Raises `ValueError` (pydantic's `ValidationError` is one) naming the field
    and, for the closed vocabulary, the accepted values.
    """
    return WrongResultRecord.model_validate(values)
