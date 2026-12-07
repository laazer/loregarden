"""What a ticket's user-facing change is for, recorded where a publisher can read it.

A PR that changes `client/src/pages` or `client/src/components` must say the
question the surface answers, the action it leads to, and what it showed on
real data, or why nobody can see the change (`.github/scripts/
pr_ux_section_check.py`, the "PR UX section" check). The `ui-design` stage
decides those answers, and wrote them only as free-text acceptance criteria.
So a tree's PR, written by `publish_tree` rather than by a person, had no
answers to give: #622 carried 917's surface changes and failed the check until
someone wrote the section by hand (2026-10-15).

The answers are recorded as a `ux_answers` artifact, validated by the check's
own rules when they are written: a bad answer is refused then, not discovered
in CI. `tree_ux_section` assembles a tree's PR section from them.

**The record also carries what the design stage DECIDED**, which the three
answers never did: each of the five states' literal copy and the controls that
stay live in it, the error state's four assertable properties, and the numbers
the design argued — every threshold with the alternative it rejected and why,
every tie-break with the asymmetry that decided it, the boundaries it does not
claim, and the release holds no automated check can reach.

**Those sections are OPTIONAL ON THIS MODEL and REQUIRED BY `missing_ux_answers`,
and the split is not tidiness.** 194 `ux_answers` artifacts are already
recorded, this model is `extra="forbid"`, and `latest_ux_answers` RAISES on a
stored record that no longer validates. Making the new sections required would
turn every one of those rows into a raise — a NEEDS_REWORK on every `ui-design`
stage of every ticket — and would jam `publish_tree` → `tree_ux_section`, which
reads the record and cannot re-record. The design stage can at least record
again; the publisher cannot. So the model keeps accepting every shape it ever
wrote, and the stage-pass check is where a UI ticket's output is held.

A UI ticket, for that check, is a design output that does NOT carry
`no_change_reason` — the output's own claim about itself, not a guess from
changed paths, which is not knowable when the design stage runs.
"""

from __future__ import annotations

import json
import re
from enum import StrEnum

from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.models.domain import Artifact, ArtifactKind, Ticket
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlmodel import Session, col, select

# Mirrors `.github/scripts/pr_ux_section_check.py`, which cannot be imported from
# here (it runs from the repository in CI, with no loregarden install); a test
# runs both on the same cases so the two cannot drift.
SURFACE_DIRS = ("client/src/pages/", "client/src/components/")
SURFACE_SUFFIXES = (".tsx", ".css")
MIN_ANSWER = 10
MIN_WAIVER = 20


#: CLAUDE.md's five states, in the order it names them. Every one of them must
#: be decided for a UI ticket: a ticket that names none of them ships the
#: default, and the default is a blank pane.
class UxState(StrEnum):
    LOADING = "loading"
    EMPTY = "empty"
    ERROR = "error"
    IN_FLIGHT = "in_flight"
    KEYBOARD = "keyboard"


#: A proper name, a path or a URL — what an "exact destination" looks like when
#: it is one. A capitalised word that is not the sentence's first is the signal:
#: "the Instances page for this workspace" names somewhere, "somewhere useful"
#: names nothing, and only the first of those is a control an operator can
#: follow.
# ceiling: 1 lower-case word with no path reads as a placeholder — upgrade: match it against
# the app's own route table, which `ui_action_catalog` already holds.
_NAMED = re.compile(r"[/`]|https?://")


def _names_a_destination(value: str) -> bool:
    if len(value) < MIN_ANSWER:
        return False
    words = value.split()
    return any(word[:1].isupper() for word in words[1:]) or bool(_NAMED.search(value))


def is_surface(path: str) -> bool:
    """Whether a changed path is one the PR UX check asks about."""
    if not path.startswith(SURFACE_DIRS) or not path.endswith(SURFACE_SUFFIXES):
        return False
    return "/__tests__/" not in path and ".test." not in path


def _answered(value: str, minimum: int) -> bool:
    return len(value) >= minimum and not value.startswith("<")


class _Section(BaseModel):
    """A decided section of a design output.

    No validator raises here, deliberately: every refusal belongs to
    `missing_ux_answers`. A model that refused a half-filled section would stop
    the recording tool storing it, and a design output the stage cannot store is
    one the stage cannot be told what is wrong with.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)


class StateCopy(_Section):
    """One state's literal copy, and what stays usable while it is on screen."""

    state: UxState
    #: The words on screen, verbatim — not a description of them. Recorded under
    #: the key `copy`, which is what it is; the attribute is spelled out because
    #: `copy` on a Pydantic model is already its (deprecated) clone method, and a
    #: field that shadows one is a warning on every import.
    literal_copy: str = Field(default="", alias="copy")
    #: "Cancel remains available". A state where nothing stays live is a real
    #: answer and must be sayable, so this is explicit rather than inferred from
    #: an empty list.
    live_controls: list[str] = Field(default_factory=list)


class ErrorState(_Section):
    """The error state's four assertable properties."""

    draft_survives: bool = False
    retry_offered: bool = False
    dismissible: bool = False
    #: Where the control goes when the cause has a known recovery.
    recovery_destination: str = ""


class Threshold(_Section):
    """An argued number: what it is, and the alternative it beat."""

    name: str = ""
    value: str = ""
    rejected_alternative: str = ""
    why: str = ""


class TieBreak(_Section):
    """A choice between two defensible options, and the asymmetry that decided it."""

    choice: str = ""
    asymmetry: str = ""


class AcceptedLimit(_Section):
    """A boundary the design does not claim, and why it does not."""

    boundary: str = ""
    reason: str = ""


class DesignHold(_Section):
    """A fact no automated check can establish: who, what act, and why."""

    person: str = ""
    act: str = ""
    reason: str = ""


class UxAnswers(BaseModel):
    """The three answers, or the reason there are none. One line each: the check
    reads a field to the end of its line."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = ""
    action: str = ""
    real_data: str = ""
    no_change_reason: str = ""

    #: Decided sections. Every one defaults to empty, and nothing here is
    #: required on the model — see the module docstring for why that is the
    #: whole design rather than an oversight.
    state_copy: list[StateCopy] = Field(default_factory=list)
    error_state: ErrorState | None = None
    thresholds: list[Threshold] = Field(default_factory=list)
    tie_breaks: list[TieBreak] = Field(default_factory=list)
    accepted_limits: list[AcceptedLimit] = Field(default_factory=list)
    holds: list[DesignHold] = Field(default_factory=list)

    @model_validator(mode="after")
    def _as_the_check_reads_them(self) -> UxAnswers:
        values = {
            "question": self.question,
            "action": self.action,
            "real_data": self.real_data,
            "no_change_reason": self.no_change_reason,
        }
        if any("\n" in value for value in values.values()):
            raise ValueError(
                "each answer is one line; the PR section reads a field to its line end"
            )
        if self.no_change_reason:
            if self.question or self.action or self.real_data:
                raise ValueError(
                    "give either question, action and real_data, or no_change_reason, not both"
                )
            if not _answered(self.no_change_reason, MIN_WAIVER):
                raise ValueError(
                    f"no_change_reason needs a real reason ({MIN_WAIVER}+ characters, "
                    "not a placeholder)"
                )
            return self
        for name in ("question", "action", "real_data"):
            if not _answered(values[name], MIN_ANSWER):
                raise ValueError(
                    f"{name} is missing or a placeholder ({MIN_ANSWER}+ characters); "
                    "or give no_change_reason instead of all three"
                )
        if not re.search(r"\d", self.real_data):
            raise ValueError(
                "real_data has no number in it: say what the sandbox showed (how many rows, the "
                "largest case), not that it looked fine"
            )
        return self

    @property
    def lines(self) -> list[str]:
        """The answers as the PR section's field lines."""
        if self.no_change_reason:
            return [f"- **No user-visible change:** {self.no_change_reason}"]
        return [
            f"- **Question:** {self.question}",
            f"- **Action:** {self.action}",
            f"- **Real data:** {self.real_data}",
        ]


def missing_ux_answers(session: Session, ticket: Ticket, *, agent_id: str) -> str:
    """Why a passing run of ``agent_id`` cannot pass ``ticket`` yet, or "".

    The design stage is the one that decides the answers, and it runs only on a
    ticket whose plan names UI paths. A pass that recorded none left the PR to
    find out in CI; it is sent back to the stage instead, with this as the reason.

    A record that gives the three answers rather than `no_change_reason` is a UI
    ticket's design output, and is held until it also carries what the
    implementer and the visual lane are held to: each state's literal copy and
    live controls, the error state's four properties, and an argument for every
    number. The refusals are HERE and never on the model — see the module
    docstring.
    """
    if agent_id != UI_DESIGN_AGENT_ID:
        return ""
    try:
        answers = latest_ux_answers(session, ticket)
    except ValueError as exc:
        return _sent_back(str(exc))
    if answers is None:
        return _sent_back(f"No UX answers are recorded for {ticket.external_id}")
    undecided = _undecided(answers)
    if undecided:
        return _sent_back(
            f"{ticket.external_id}'s design output gives the three answers, so it is a UI "
            "ticket's output, and it has not decided: " + "; ".join(undecided)
        )
    return ""


def _sent_back(problem: str) -> str:
    return (
        f"{problem}, and this stage cannot pass without them: the ticket's PR builds its "
        "'User-facing surfaces' section from them, the implementer is held to the copy and "
        "controls decided here, and the visual review lane cites them. Call "
        "`loregarden_record_ux_answers` with question, action and real_data (plus state_copy "
        "for each of the five states, error_state, and an argued threshold wherever the design "
        "picked a number), or with no_change_reason when nobody can see the change, then "
        "report pass again."
    )


def _undecided(answers: UxAnswers) -> list[str]:
    """What a UI ticket's design output still owes, each named so it can be fixed.

    Empty for an output carrying `no_change_reason`: there is no surface, so
    there are no states to decide. Empty too for an output that argues no
    number, claims every boundary and needs nobody's hands — that is a real
    design, and requiring the lists non-empty would turn the record into a form
    everyone fills with placeholders, which is how the three free-text answers
    failed in the first place.
    """
    if answers.no_change_reason:
        return []
    return [
        *_states_undecided(answers.state_copy),
        *_error_state_undecided(answers.error_state, answers.accepted_limits),
        *_argument_undecided(answers),
    ]


def _states_undecided(decided: list[StateCopy]) -> list[str]:
    owed: list[str] = []
    named = {entry.state for entry in decided}
    for state in UxState:
        if state not in named:
            owed.append(f"the {state.value} state's literal copy and live controls")
    for entry in decided:
        if not entry.literal_copy:
            owed.append(f"the {entry.state.value} state's literal copy (the words, verbatim)")
        if not [control for control in entry.live_controls if control]:
            owed.append(
                f"which controls stay live in the {entry.state.value} state "
                '(say so explicitly, as in "nothing is interactive while loading")'
            )
    return owed


def _declines(limits: list[AcceptedLimit], property_name: str) -> bool:
    """Whether an accepted limit, with its reason, names ``property_name`` as not claimed.

    A property is named by its own word in the limit's boundary ("the error state
    is NOT dismissible"). A limit with no reason does not count: it is owed
    already, by `_argument_undecided`.
    """
    word = re.compile(rf"\b{re.escape(property_name)}\b", re.IGNORECASE)
    return any(limit.reason and word.search(limit.boundary) for limit in limits)


def _error_state_undecided(
    error_state: ErrorState | None, limits: list[AcceptedLimit]
) -> list[str]:
    """What the error state owes. Each property is claimed by default; a design
    that argues against one says so in `accepted_limits`, with its reason, which
    the visual lane then reports as accepted rather than as a finding. A bare
    `False` is refused: lg-code-knowledge-1342 decided its "could not check"
    card must not be dismissible, since dismissing it reads as "no collision",
    and had no way to say so."""
    if error_state is None:
        return [
            "the error state's four properties (error_state: draft_survives, retry_offered, "
            "dismissible, and the destination a known recovery opens)"
        ]
    claimed = (
        ("draft_survives", error_state.draft_survives),
        ("retry_offered", error_state.retry_offered),
        ("dismissible", error_state.dismissible),
    )
    owed = [
        f"error_state.{name}: claim it, or name it in accepted_limits with the reason "
        "this design does not"
        for name, is_claimed in claimed
        if not is_claimed and not _declines(limits, name)
    ]
    if not _names_a_destination(error_state.recovery_destination):
        owed.append(
            "error_state.recovery_destination: name the exact destination the control opens "
            f"(a page, a tab, a path), not {error_state.recovery_destination!r}"
        )
    return owed


def _argument_undecided(answers: UxAnswers) -> list[str]:
    owed: list[str] = []
    for threshold in answers.thresholds:
        named = threshold.name or threshold.value or "an unnamed threshold"
        if not threshold.rejected_alternative:
            owed.append(f"the alternative {named} rejected")
        elif not threshold.why:
            owed.append(f"why {named} rejected {threshold.rejected_alternative}")
    for tie_break in answers.tie_breaks:
        if not tie_break.asymmetry:
            owed.append(f"the asymmetry that decided {tie_break.choice or 'an unnamed tie-break'}")
    for limit in answers.accepted_limits:
        if not limit.reason:
            owed.append(f"why the design does not claim {limit.boundary or 'a named boundary'}")
    for hold in answers.holds:
        hold_fields = (("person", hold.person), ("act", hold.act), ("reason", hold.reason))
        owed.extend(
            f"a release hold's {name}; a hold with none is one nobody owns"
            for name, value in hold_fields
            if not value
        )
    return owed


def latest_ux_answers(session: Session, ticket: Ticket) -> UxAnswers | None:
    """The answers last recorded for ``ticket``, or None when it has none.

    A recorded artifact that no longer validates raises ``ValueError`` naming
    it: this module wrote it, so a row that fails is a defect, not an answer, and
    the caller reports it rather than reading it as "no answers".
    """
    artifact = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.UX_ANSWERS)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    if artifact is None:
        return None
    try:
        return UxAnswers.model_validate(json.loads(artifact.content_json or "{}"))
    except (ValidationError, ValueError) as exc:
        raise ValueError(
            f"{ticket.external_id}'s recorded UX answers ({artifact.id}) no longer validate: {exc}"
        ) from exc
