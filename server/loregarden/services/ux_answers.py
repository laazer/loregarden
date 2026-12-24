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
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.models.domain import Artifact, ArtifactKind, Ticket
from loregarden.services.artifact_write import write_artifact
from loregarden.services.block_catalog import (
    NONE_APPLIED_PREFIX,
    blocks_covering_name,
    none_applied_reason,
    resolve_components,
)
from loregarden.services.block_catalog_lookup import (
    catalog_was_read,
    look_up_blocks,
)
from loregarden.services.block_catalog_notice import record_component_set_not_checked
from loregarden.services.path_claims import is_repo_relative
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlmodel import Session, select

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


#: What a surface is FOR, from the surveyed impeccable taxonomy. Four words and
#: no fifth: the same instruction inverts across them ("quieter" on an operator
#: surface means less colour and less motion, not a more restrained palette), so
#: an output that decides anything before naming the mode has decided it in some
#: other mode's terms. A fifth term is a product decision and arrives as its own
#: ticket, which is why `test_the_surface_mode_vocabulary_is_exactly_four_words`
#: asserts the member set by equality.
class SurfaceMode(StrEnum):
    PERSUADE = "persuade"
    OPERATE = "operate"
    READ = "read"
    EXPERIENCE = "experience"


#: How far a surface's design decisions reach. Silence is not either answer:
#: a per-surface decision that does not say whether it changes the global design
#: system is read as changing it by the next agent that finds it, so the field
#: has no default and `_undecided` names it.
class GlobalSystemEffect(StrEnum):
    SCOPED_ADAPTATION = "scoped_adaptation"
    CHANGES_GLOBAL_SYSTEM = "changes_global_system"


#: The visual lane's one-word verdict on what was actually built.
class Disposition(StrEnum):
    SHIP = "ship"
    SHIP_WITH_FIXES = "ship_with_fixes"
    DO_NOT_SHIP = "do_not_ship"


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
    """The error state's four assertable properties.

    The three booleans are `None` until the design DECIDES one, because a
    decided `False` and an unanswered property are different answers and a
    plain `bool` could not tell them apart: lg-code-knowledge-1342 decided its
    "could not check" card must not be dismissible, and its `False` read as
    silence. `None` is owed; `True` and `False` are both answers the
    implementer is held to. The record is dumped with `exclude_none`, so an
    undecided property is ABSENT from the stored row rather than stored as
    null.
    """

    draft_survives: bool | None = None
    retry_offered: bool | None = None
    dismissible: bool | None = None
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


class MeasuredValue(_Section):
    """One value read off the render: what it is, and what it measured.

    Name and value, with the unit inside the value, and no fixed schema of which
    values are measured — a fixed list of required names becomes a form filled
    with placeholders, which is how the three free-text answers failed in the
    first place.
    """

    name: str = ""
    value: str = ""


class BuiltSurface(_Section):
    """What the visual lane measured on the surface that was actually built.

    Unlike every other section here, this one's refusals are ON THE MODEL. That
    is the one deliberate exception to this module's split, and it is safe for
    exactly one reason: no stored row carries `built_surface`, so a model-level
    refusal about it cannot turn one of the 194 recorded rows into a raise.
    `test_ux_answers_recorded_shapes_still_validate.py` holds that line.

    The rule that reads this block TOGETHER with the design output's `mode` is
    on `UxAnswers` rather than here, because only the composed record knows the
    mode the surface was designed in.
    """

    recorded_from: str
    measured_values: list[MeasuredValue] = Field(default_factory=list)
    #: No default: a block that recorded its measurements and no verdict would
    #: read as having shipped.
    disposition: Disposition
    requested_fixes: list[str] = Field(default_factory=list)
    #: Three-valued on purpose. `None` is the unexamined case and must not read
    #: as True; an `operate` surface owes a real answer (`_operate_answer`).
    standard_components_only: bool | None = None
    non_standard_found: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _honestly(self) -> BuiltSurface:
        if not _named(self.measured_values, lambda value: value.name and value.value):
            raise ValueError(
                "a captured surface records at least one measured value, each with a name and "
                "a value (the unit inside the value): a block with none is the intent again, "
                "not what was built"
            )
        if self.disposition is not Disposition.SHIP and not _named(self.requested_fixes):
            raise ValueError(
                f"a disposition of {self.disposition.value} names its requested_fixes: a "
                "verdict with no fix asked for is one the implementer cannot act on"
            )
        return self


def _named(entries: list, answered=bool) -> bool:
    """Whether `entries` holds at least one entry that answers something.

    A one-entry list of blanks is the shape a form gets filled with, and it has
    the length every `len(...) >= 1` guard asks for.
    """
    return any(answered(entry) for entry in entries)


class UxAnswers(BaseModel):
    """The three answers, or the reason there are none. One line each: the check
    reads a field to the end of its line."""

    #: `use_attribute_docstrings`: the field prose below is what the recording
    #: tool's generated schema advertises to the design stage, so a field's
    #: existence and its meaning are written in one place. It goes HERE, on the
    #: model that declares the fields, because the config on a subclass (the
    #: tool's `Call`, `services/operations/ux_answers_operations.py`) does not
    #: reach a parent's fields. A `#:` comment is invisible to pydantic.
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, use_attribute_docstrings=True
    )

    question: str = ""
    """One sentence from the operator's side: what this surface answers for them."""
    action: str = ""
    """The link, button or filter they use next."""
    real_data: str = ""
    """What it showed on real data (task sandbox), with at least one measured number."""
    no_change_reason: str = ""
    """Instead of the three: why nobody can see this change (20+ characters)."""

    # Decided sections. Every one defaults to empty, and nothing here is
    # required on the model — see the module docstring for why that is the
    # whole design rather than an oversight.
    state_copy: list[StateCopy] = Field(default_factory=list)
    """Each state's literal copy and the controls that stay usable in it."""
    error_state: ErrorState | None = None
    """What the error state does with the operator's draft, a retry and a dismissal."""
    thresholds: list[Threshold] = Field(default_factory=list)
    """Every number the design decided, with the alternative it beat and why."""
    tie_breaks: list[TieBreak] = Field(default_factory=list)
    """Each choice made, and the asymmetry that decided it."""
    accepted_limits: list[AcceptedLimit] = Field(default_factory=list)
    """Each boundary the design does not claim, and why it does not claim it."""
    holds: list[DesignHold] = Field(default_factory=list)
    """What a person must establish, what they do, and why no check can reach it."""

    # The surface record's own subject: the files this output governs. Shape-
    # validated repo-relative and never checked against the disk — the design
    # stage runs BEFORE the implementer writes them, so an existence check
    # would refuse every honest design on a new surface.
    primary_target: str = ""
    """The repo-relative source file this design governs, e.g.
    client/src/pages/Review.tsx. It need not exist on disk yet."""
    related_targets: list[str] = Field(default_factory=list)
    """The other repo-relative files it governs. A second surface goes here:
    there is one surface record per ticket."""

    # What the surface is for, and the authority its decisions carry. Both
    # refuse silence in `_undecided` rather than defaulting: a default mode
    # makes every unnamed surface read as an operator one and silences the
    # restraint below, and a default effect makes silence claim an answer.
    mode: SurfaceMode | None = None
    """What the surface is for: persuade, operate, read or experience. There is
    no default, because the same instruction inverts across them."""
    signature_move: list[str] = Field(default_factory=list)
    """On an operate surface: the ONE move that is this surface's own. The mode
    lends type, palette, density and one signature move — never the layout, the
    navigation model or the controls."""
    standard_components: list[str] = Field(default_factory=list)
    """On an operate surface: the platform components it is built from."""
    global_system_effect: GlobalSystemEffect | None = None
    """scoped_adaptation or changes_global_system. Silence is not either answer."""
    global_system_note: str = ""
    """The bound in words (20+ characters): who approved it, against which
    revision, and how far the decision reaches."""

    built_surface: BuiltSurface | None = None
    """What the visual lane measured, amended on by `amend_with_built_surface`
    and written by nothing else. Held back from the design stage's own tool."""
    revision: int = 0
    """What makes the amendment findable: it lives inside `content_json`, so
    `latest_ux_answers` sorts on it in Python rather than in SQL. Held back from
    the design stage's own tool."""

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

    @model_validator(mode="after")
    def _the_operate_buildability_answer(self) -> UxAnswers:
        """R7's third refusal, which needs the mode and the built block together.

        Only fires where BOTH are present. An unknown mode is not `operate`:
        every stored row carries none, and guessing would hold an amendment on
        a question nobody was asked.
        """
        if self.built_surface is None or self.mode is not SurfaceMode.OPERATE:
            return self
        built = self.built_surface
        if built.standard_components_only is None:
            raise ValueError(
                "an operate surface owes standard_components_only: a comp an engineer could "
                "not build from the platform's standard components is a picture of the tool, "
                "not the tool, and an unanswered question is not a yes"
            )
        if not built.standard_components_only and not _named(built.non_standard_found):
            raise ValueError(
                "standard_components_only is false, so non_standard_found names what was "
                "found: a finding with no names is one nobody can act on"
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
    undecided = _undecided(session, answers)
    if undecided.catalog_unread_reason:
        # The refusal to run the component check does not hold the stage (897's
        # settled G2: an agent cannot fix a library it cannot see), but it is not
        # nothing either. This is the one place with both the Ticket and the
        # reason, so this is where the record is written.
        record_component_set_not_checked(session, ticket, undecided.catalog_unread_reason)
    if undecided.owed:
        return _sent_back(
            f"{ticket.external_id}'s design output gives the three answers, so it is a UI "
            "ticket's output, and it has not decided: " + "; ".join(undecided.owed)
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


@dataclass(frozen=True)
class _Undecided:
    """What a design output owes, beside a check that could not run at all.

    Two fields and never one. `owed` holds the stage; `catalog_unread_reason`
    does not, and conflating them is this ticket's own defect — the reason is
    carried so the record can say the component check examined nothing, not so
    the stage can be sent back over a library nobody could open.
    """

    owed: tuple[str, ...] = ()
    #: `look_up_blocks`'s written reason when the shared library could not be
    #: read, else "". Non-empty means the component check DID NOT RUN; it never
    #: means a component is missing.
    catalog_unread_reason: str = ""


def _undecided(session: Session, answers: UxAnswers) -> _Undecided:
    """What a UI ticket's design output still owes, each named so it can be fixed.

    Empty for an output carrying `no_change_reason`: there is no surface, so
    there are no states to decide. Empty too for an output that argues no
    number, claims every boundary and needs nobody's hands — that is a real
    design, and requiring the lists non-empty would turn the record into a form
    everyone fills with placeholders, which is how the three free-text answers
    failed in the first place.

    `catalog_unread_reason` rides along because `_catalog_undecided` has no
    `Ticket` and so cannot file the notice itself; `missing_ux_answers` has both.
    """
    if answers.no_change_reason:
        return _Undecided()
    catalog = _catalog_undecided(session, answers)
    return _Undecided(
        owed=(
            *_targets_undecided(answers),
            *_mode_undecided(answers),
            *catalog.owed,
            *_authority_undecided(answers),
            *_states_undecided(answers.state_copy),
            *_error_state_undecided(answers.error_state, answers.accepted_limits),
            *_argument_undecided(answers),
        ),
        catalog_unread_reason=catalog.catalog_unread_reason,
    )


def _targets_undecided(answers: UxAnswers) -> list[str]:
    """R1: the record names the files it governs, and names them repo-relative.

    Shape only, and never the disk: this runs before the implementer writes the
    file, so a path not yet there is an honest answer.
    """
    owed: list[str] = []
    if not answers.primary_target:
        owed.append(
            "primary_target: the repo-relative source file this design governs "
            "(client/src/pages/Review.tsx), which the surface record is keyed to"
        )
    elif not is_repo_relative(answers.primary_target):
        owed.append(
            f"primary_target: {answers.primary_target!r} is not repo-relative — no leading "
            "/ or ~, no .. segment, no URL scheme and no drive letter"
        )
    owed.extend(
        f"related_targets: {target!r} is not a repo-relative source file"
        for target in answers.related_targets
        if not target or not is_repo_relative(target)
    )
    return owed


def _mode_undecided(answers: UxAnswers) -> list[str]:
    """R4 and R5: the mode is named, and on an `operate` surface it restrains.

    The restraint is Operate's alone — the same instruction inverts across modes
    — so a `persuade` or `experience` surface is asked for none of it. Each of
    the three refusals names its own field: a stage told "the operate restraint
    is not satisfied" has to guess which of three to fix.
    """
    if answers.mode is None:
        return [
            "mode: what this surface is for, one of "
            + ", ".join(member.value for member in SurfaceMode)
            + " (there is no default; the same instruction inverts across them)"
        ]
    if answers.mode is not SurfaceMode.OPERATE:
        return []
    owed: list[str] = []
    moves = [move for move in answers.signature_move if move]
    if not moves:
        owed.append(
            "signature_move: an operate surface is lent type, palette, density and ONE "
            "signature move — name it"
        )
    elif len(answers.signature_move) > 1:
        owed.append(
            f"signature_move: {len(answers.signature_move)} moves are named, and the "
            "restraint is one"
        )
    if not _named(answers.standard_components):
        owed.append(
            "standard_components: the platform components this surface is built from — a comp "
            "an engineer could not build from them is a picture of the tool, not the tool"
        )
    return owed


def _catalog_undecided(session: Session, answers: UxAnswers) -> _Undecided:
    """R5's catalog half: every component an operate surface names is a real block.

    `standard_components` was free text resolved against nothing, so a record
    could read as platform-backed while naming a component nobody publishes —
    which is how 40-odd modals got written beside a `ConfirmDialog` that covers
    seven of them. The name is what makes the hold fixable: "names a component
    the catalog does not provide" is true, and actionable by nobody.

    **The hold is on a name the library already covers, not on every name the
    library lacks.** `standard_components` records a surface's own platform, and
    a consuming repository's platform is its own component set — this one's is
    `client/src/components/ui`, which `client/package.json` sources from no
    shared library. Resolving every name against the kit alone held 55 of the 59
    stored operate rows (measured read-only 2026-12-15) and told each to name an
    entry that will never exist. `blocks_covering_name` is the universe instead:
    a name the kit covers is a block that was written twice, and a name it covers
    nothing of is the honest answer.

    Scoped to `operate`, like the existing `standard_components` refusal: the
    restraint is Operate's alone, and a refusal keyed on "the record has a mode"
    asks a persuade surface for a component list nobody owes.

    **An UNREADABLE catalog does not hold the stage, and the hold never names a
    component as unresolvable when nothing was read.** `if name not in
    catalog_names` is the obvious implementation and it reports every component
    as unresolvable for a library nobody could open — this ticket's own defect
    reproduced inside its own fix, sending ui-design back to rename a component
    that exists. An agent cannot fix a library it cannot see.

    **It is reported, though.** Not holding the stage was right and was left
    unobservable: the written reason came back here and was discarded, so a pass
    that examined zero blocks looked exactly like one that examined the library
    and found nothing over the same ground. It now travels up in
    `catalog_unread_reason` to `missing_ux_answers`, which files it as a
    non-blocking notice (`services.block_catalog_notice`).

    A prerequisite SKIP is not held either: that the surface lacks a provider one
    candidate block wanted is a real answer, and `resolve_components` reports it.
    """
    if answers.mode is not SurfaceMode.OPERATE:
        return _Undecided()
    owed = [
        f"standard_components: {name!r} carries the none-applied finding with no reason after "
        f"it — say what the catalog has no block for, or name the block you used; a bare "
        f"{NONE_APPLIED_PREFIX!r} states nothing"
        for name in answers.standard_components
        if (_none := none_applied_reason(name)) is not None and not _answered(_none, MIN_ANSWER)
    ]
    reply = look_up_blocks(session)
    if not catalog_was_read(reply):
        return _Undecided(owed=tuple(owed), catalog_unread_reason=reply["reason"])
    entries = reply["entries"]
    # The providers THIS surface has are the ones its own record declares. An
    # empty set here would skip every entry declaring `@requires` at this call
    # site unconditionally, so C12's behaviour would be right in the resolver and
    # wrong everywhere it is used; an operate record naming both `SplitPane` and
    # the `ThemeProvider` it needs has satisfied the prerequisite and must not be
    # told otherwise.
    resolution = resolve_components(
        answers.standard_components, entries, provided=_declared_providers(answers)
    )
    for name in resolution.unresolved:
        covered = blocks_covering_name(entries, name)
        if not covered:
            # The library publishes nothing over this ground, so the name is the
            # honest answer and not an unresolvable one. See
            # `blocks_covering_name` for why this is the resolution universe:
            # holding here instead sends every operate surface in a repository
            # that does not consume the kit back to name an entry nobody will
            # ever publish.
            continue
        owed.append(
            f"standard_components: {name!r} resolves to no block in the shared library, which "
            f"already publishes {', '.join(sorted(covered))} over the same ground — name the "
            "entry `loregarden_list_blocks` returns, or record the explicit finding "
            f"'{NONE_APPLIED_PREFIX} <why nothing applied>'"
        )
    return _Undecided(owed=tuple(owed))


def _declared_providers(answers: UxAnswers) -> frozenset[str]:
    """The providers the record itself declares, for `resolve_components`.

    A surface's component list is also its provider list: a record that names
    `ThemeProvider` is a context that has one. Blank entries and explicit
    none-applied findings name no provider.
    """
    return frozenset(
        name.strip()
        for name in answers.standard_components
        if name.strip() and none_applied_reason(name) is None
    )


def _authority_undecided(answers: UxAnswers) -> list[str]:
    """R6: the bound is one of two words plus a substantive note.

    Silence is refused rather than read as either answer, because a decision
    that does not say whether it changes the global design system is read as
    changing it by the next agent that finds it.
    """
    owed: list[str] = []
    if answers.global_system_effect is None:
        owed.append(
            "global_system_effect: "
            + " or ".join(member.value for member in GlobalSystemEffect)
            + " — silence is not either answer"
        )
    if not _answered(answers.global_system_note, MIN_WAIVER):
        owed.append(
            f"global_system_note: a real note ({MIN_WAIVER}+ characters) naming the approver, "
            "the revision and how far the decision reaches"
        )
    return owed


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

    This is the second way to answer one, and it stands beside the first: a
    design that decides `False` has answered, and a design that leaves the
    property undecided may still discharge it by arguing the boundary here.
    """
    word = re.compile(rf"\b{re.escape(property_name)}\b", re.IGNORECASE)
    return any(limit.reason and word.search(limit.boundary) for limit in limits)


def _error_state_undecided(
    error_state: ErrorState | None, limits: list[AcceptedLimit]
) -> list[str]:
    """What the error state owes: the properties nobody answered, and no others.

    A property is owed while it is `None`. A decided `False` is an answer, and
    one the implementer is held to as firmly as a `True`:
    lg-code-knowledge-1342 decided its "could not check" card must not be
    dismissible, since dismissing it reads as "no collision", and its `False`
    was refused as silence — a checker that cannot hear "no" asks every design
    that means it to either lie or argue its way out. A design may still
    discharge an undecided property by naming it in `accepted_limits` with its
    reason, which the visual lane reports as accepted rather than as a finding.
    """
    if error_state is None:
        return [
            "the error state's four properties (error_state: draft_survives, retry_offered, "
            "dismissible, and the destination a known recovery opens)"
        ]
    decided = (
        ("draft_survives", error_state.draft_survives),
        ("retry_offered", error_state.retry_offered),
        ("dismissible", error_state.dismissible),
    )
    owed = [
        f"error_state.{name}: answer it true or false, or name it in accepted_limits with "
        "the reason this design does not decide it"
        for name, answer in decided
        if answer is None and not _declines(limits, name)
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
        # Not `named`: this function already binds that to a threshold's own
        # name above, and re-binding one local to a str and then to a tuple of
        # pairs is what mypy's `str-unpack` catches.
        parts = (("person", hold.person), ("act", hold.act), ("reason", hold.reason))
        owed.extend(
            f"a release hold's {part}; a hold with none is one nobody owns"
            for part, value in parts
            if not value
        )
    return owed


def _stored_rows(session: Session, ticket: Ticket) -> Sequence[Artifact]:
    """Every `ux_answers` row ``ticket`` has stored.

    The `Artifact.ticket_id ==` clause is load-bearing: without it a reader
    ranks another ticket's record first and a writer hands this ticket a
    revision taken from somebody else's history.
    """
    return session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.UX_ANSWERS
        )
    ).all()


def stored_body(artifact: Artifact) -> dict[str, object] | None:
    """``artifact``'s stored body as a JSON object, or None when it is not one.

    **The ONE place this column is parsed.** `content_json` is free text and
    nothing on the table constrains it, so every question asked of a stored row
    — what revision it claims, whether the shadow invariant's repair can copy
    it forward — is asked through here. Two independent `json.loads` over one
    column is how `raw_revision` came to be total against an enumerated list of
    exceptions while `stored_body` was total against a closed shape: the second
    catalogue missed `OverflowError`, and an `ArithmeticError` out of the rank
    key passes every catch site, all of which catch `ValueError`
    (lg-carry-product-3026 R3).

    A fresh dict rather than the parsed object, so a caller may assign into it
    without editing anything shared — `restore_newest_design_output` copies a
    body forward and moves only `revision`, and a body that is not a JSON
    object cannot take that assignment. Making the rank key total
    (lg-carry-product-3026 R6) widened that detector over bodies the repair
    still could not read, so the raise moved from the detector to the repair —
    onto the reconcile timer, after `run_invariant` had already written the
    re-entry finding (lg-carry-product-3228). Asking here, once, is what keeps
    the two halves from parting.
    """
    try:
        # Narrowed to the two failures a parse of this column has: `json.loads`
        # raises ValueError on a body that is not JSON, and `{**x}` raises
        # TypeError on JSON that is not an object (a list, a string, a number,
        # null). Both mean "there is no object here", which is None. Nothing
        # beyond the parse happens inside the `try`, which is what keeps this
        # list closed — see `raw_revision` for the hole that opened when a
        # coercion sat in here too.
        return {**json.loads(artifact.content_json or "{}")}
    # py-silent: allow - the answer IS the return value, not a swallow: None
    # means "not a JSON object", which every caller branches on. Nothing is
    # lost either — the row is handed to `latest_ux_answers_is_readable`, which
    # reports it on every pass with the act that clears it.
    except (ValueError, TypeError):
        return None


def raw_revision(artifact: Artifact) -> int:
    """The revision ``artifact`` CLAIMS, read from its stored body without trusting it.

    Total, and total by SHAPE rather than by a list of exceptions: the body is
    parsed once by `stored_body`, and the stored value is then READ, not
    coerced. Anything that is not an `int` claims nothing, which is 0 — a body
    that is not JSON, JSON that is not an object, and a `revision` that is a
    float, a numeric string, a bool or `null` all answer 0. Ranking runs over
    rows the model refuses, so a rank key that raises only moves the outage one
    layer down, where no catch site is watching for it.

    `int()` used to do this job and it was wrong twice over. It RAISED on a
    `revision` of `1e400` — valid RFC 8259 JSON, which `json.loads` makes
    `float('inf')` and `int` refuses with `OverflowError`, an `ArithmeticError`
    that no catch site holds (every one of them catches `ValueError`), so it
    escaped all four readers, refused the re-record remedy through
    `next_ux_revision`, and killed both reconcile detectors on the periodic
    pass. And where it did not raise it INVENTED: `2.7` ranked 2, `"3"` ranked
    3, `True` ranked 1 — revisions no row ever claimed. `type(...) is int`, not
    `isinstance`, because `isinstance(True, int)` is True and a bool claims no
    revision either.

    0 is the right default in both directions: every row stored today carries no
    `revision` at all, and the amendment's first write is `revision + 1`.

    Public because it is reused: `ux_answers_revisions` imports it rather than
    keeping a second copy. The two modules share this reader and NOT their sort
    keys: `latest_ux_answers` ranks `(revision, created_at)` while `_shadowed`
    ranks `(created_at, revision)` precisely to detect the two disagreeing.
    """
    body = stored_body(artifact)
    claimed = body.get("revision", 0) if body is not None else 0
    return claimed if type(claimed) is int else 0


def latest_stored_row(artifacts: Sequence[Artifact]) -> Artifact:
    """The row `latest_ux_answers` would return out of ``artifacts``.

    Ranked `(raw revision, created_at)`, on the raw stored field, so the choice
    is made before anything is validated. Shared with the readability invariant,
    which must ask the same question of the same rows.
    """
    return max(artifacts, key=lambda artifact: (raw_revision(artifact), artifact.created_at))


def latest_ux_answers(session: Session, ticket: Ticket) -> UxAnswers | None:
    """The answers last recorded for ``ticket``, or None when it has none.

    Latest is ``max(revision, created_at)``, computed in Python: `revision`
    lives inside `content_json` and is not a column, so there is nothing to
    ORDER BY. The visual lane's amendment carries `revision + 1`, and it can
    share a `created_at` with the design output it amends — a tie SQLite breaks
    by rowid, which is to say by luck.

    **The read is lazy, and that is this function's contract.** Candidates are
    ranked on the RAW `revision` and only the winner is validated. Validating
    every row first turned one row written under a looser model into a
    permanent outage on four readers, over append-only history no agent can
    repair: a ticket with a valid newer record could not be read at all
    (lg-carry-product-3026).

    A recorded artifact that no longer validates raises ``ValueError`` naming
    THAT row: this module wrote it, so a row that fails is a defect, not an
    answer, and whoever reads the hold is sent to the row that failed rather
    than to one that validates fine. The raise is kept for the row RETURNED —
    an older row nobody reads harms nobody, and skipping an invalid row that
    wins would hand back a record the ticket superseded.
    """
    artifacts = _stored_rows(session, ticket)
    if not artifacts:
        return None
    return _validated(ticket, latest_stored_row(artifacts))


def next_ux_revision(session: Session, ticket: Ticket) -> int:
    """The revision a new design output for ``ticket`` takes: one past the highest stored.

    `latest_ux_answers` ranks by revision before time, and the visual lane's
    amendment carries `revision + 1`. A design output re-recorded after an
    amendment at revision 0 therefore read as OLDER than the amendment it
    replaced, so the design stage could never supersede it: blob-sprite-studio-224
    re-recorded twice and was held on a revision-3 amendment both times, until
    the convergence guard blocked it as stuck.

    **It validates nothing, so it cannot raise.** The only writer of a design
    output calls it (`operations/ux_answers_operations._record`), so while it
    read through `latest_ux_answers` the act both of the visual lane's held
    messages name — "re-record the design answers, then report pass again" —
    was refused by the record tool with the very `ValueError` that caused the
    hold. Counting past the highest RAW revision, rather than the highest
    readable one, also keeps the re-record above the unreadable row it
    supersedes instead of tying with it.
    """
    return (
        max((raw_revision(artifact) for artifact in _stored_rows(session, ticket)), default=-1) + 1
    )


def unreadable_reason(artifact: Artifact) -> str:
    """Why ``artifact`` can no longer be read back, or "" when it reads fine.

    The question `_validated` asks, without the raise, for the readability
    invariant's detector: a detector that validated by catching the reader's
    own exception would have to re-derive which row the reader picked.
    """
    try:
        _parsed(artifact)
    except (ValidationError, ValueError) as exc:
        return str(exc)
    return ""


def _parsed(artifact: Artifact) -> UxAnswers:
    return UxAnswers.model_validate(json.loads(artifact.content_json or "{}"))


def _validated(ticket: Ticket, artifact: Artifact) -> UxAnswers:
    try:
        return _parsed(artifact)
    except (ValidationError, ValueError) as exc:
        raise ValueError(
            f"{ticket.external_id}'s recorded UX answers ({artifact.id}) no longer validate: {exc}"
        ) from exc


def amend_with_built_surface(session: Session, ticket: Ticket, built: BuiltSurface) -> UxAnswers:
    """Amend ``ticket``'s surface record with what the visual lane measured.

    The ONE writer of the as-built half, and it takes no design field: the lane
    is the agent a reader judges by this record, so what stands between it and
    editing the contract it reports on is that its door cannot carry one. Every
    design field is copied verbatim from the latest record and the new row is
    appended — artifacts are append-only, and the design output must stay
    readable, because it is the record of what was PROMISED.

    Raises ``ValueError`` when the ticket has no record to amend: minting the
    first `ux_answers` row a ticket ever had would be the lane writing the
    design output nobody wrote.
    """
    current = latest_ux_answers(session, ticket)
    if current is None:
        raise ValueError(
            f"{ticket.external_id} has no recorded UX answers to amend: the as-built block goes "
            "on the design stage's own record, and there is none. Record the design output with "
            "`loregarden_record_ux_answers` first."
        )
    # Re-validated rather than copied through `model_copy`, which skips every
    # validator: the operate buildability rule reads the design output's mode
    # and this block together, and a lane that sends an unanswered one is told
    # here rather than storing a record the next reader refuses.
    amended = UxAnswers.model_validate(
        current.model_dump(mode="json", by_alias=True, exclude_none=True)
        | {
            "built_surface": built.model_dump(mode="json"),
            "revision": current.revision + 1,
        }
    )
    write_artifact(
        session,
        ticket,
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.UX_ANSWERS,
            title="UX answers",
            content_json=json.dumps(
                amended.model_dump(mode="json", by_alias=True, exclude_none=True)
            ),
        ),
    )
    return amended
