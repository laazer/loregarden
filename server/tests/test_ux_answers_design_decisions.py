"""The design output decides each state's copy, its live controls, and its numbers.

AC10 and AC11 of lg-carry-product-885. The refusals live in
`services.ux_answers.missing_ux_answers` — the STAGE-PASS CHECK — and the new
sections are OPTIONAL on the `UxAnswers` model. That split is decision D3, and
`test_ux_answers_recorded_shapes_still_validate.py` is its guard: a refusal
moved onto the model invalidates 194 recorded artifacts and jams the publisher.

So every "is refused" test here asserts that `missing_ux_answers` returns a
reason, never that `UxAnswers.model_validate` raises. A model-level refusal test
would assert the implementation D3 forbids.

A UI ticket, for this check, is settled by the spec stage: a design output that
does NOT carry `no_change_reason`.

**lg-carry-product-2709 adds R1, R3, R4, R5, R6 and R8 to this module**: the
files the record governs, the four-word mode vocabulary, the operate restraint,
the authority bound, and the one writer of the as-built amendment. They follow
the same split — optional on the model, refused by `missing_ux_answers` — for
the same reason, with one deliberate exception argued where it is tested
(`built_surface`, which no stored row carries, so a model-level refusal about it
cannot invalidate one).

The new symbols are reached through the MODULE (`ux_answers.SurfaceMode`) rather
than imported by name, so that this file still COLLECTS while the implementation
is red. A `from … import SurfaceMode` at the top would turn the 30 tests above
into collection errors, and those tests are the regression guard the implementer
runs between steps.
"""

from __future__ import annotations

import inspect

import pytest
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.mcp.operation_tools import operation_tool_schema
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Artifact, ArtifactKind, Ticket
from loregarden.services import ux_answers
from loregarden.services.ux_answers import UxAnswers, UxState, latest_ux_answers, missing_ux_answers
from sqlmodel import Session, select
from tests.factories import make_ticket, make_workspace

RECORD_TOOL = "loregarden_record_ux_answers"

#: AC10's "the five". CLAUDE.md's five states, in the order it names them.
FIVE_STATES = ("loading", "empty", "error", "in_flight", "keyboard")

THREE_ANSWERS = {
    "question": "Which review lanes have looked at this ticket in a browser?",
    "action": "Open the visual lane's captures from the review row",
    "real_data": "4 lanes over 204 recorded visual_qa runs on the sandbox snapshot",
}


def _state(state: str, **overrides) -> dict:
    payload = {
        "state": state,
        "copy": f"Waiting for permission… ({state})",
        "live_controls": ["Cancel"],
    }
    payload.update(overrides)
    return payload


def _error_state(**overrides) -> dict:
    payload = {
        "draft_survives": True,
        "retry_offered": True,
        "dismissible": True,
        "recovery_destination": "the Instances page for this workspace",
    }
    payload.update(overrides)
    return payload


#: The fields lg-carry-product-2709 adds to a UI ticket's design output. Named
#: here as STRINGS so this module collects before they exist: the point of the
#: red phase is a named failure, not a collection error.
NEW_DESIGN_FIELDS = (
    "primary_target",
    "related_targets",
    "mode",
    "signature_move",
    "standard_components",
    "global_system_effect",
    "global_system_note",
)

#: R1, R4, R5 and R6, in the shape a complete `operate` surface answers them.
#: `operate` is the baseline because every loregarden surface is one, so the
#: restraint branch is the one the suite exercises by default.
DESIGN_DECISIONS = {
    "primary_target": "client/src/pages/Review.tsx",
    "related_targets": ["client/src/components/review/LaneRow.tsx"],
    "mode": "operate",
    "signature_move": ["the lane strip's severity gradient down the left gutter"],
    "standard_components": ["Button", "Select", "ModalShell"],
    "global_system_effect": "scoped_adaptation",
    "global_system_note": (
        "Approved by the product owner against revision 11; reaches the review page only, "
        "and the gutter gradient is an intentional local override of the card border token."
    ),
}


def _ui_output(**overrides) -> dict:
    """A design output for a UI ticket that satisfies AC10, AC11 and R1/R4/R5/R6."""
    payload = {
        **THREE_ANSWERS,
        **DESIGN_DECISIONS,
        "state_copy": [_state(state) for state in FIVE_STATES],
        "error_state": _error_state(),
        "thresholds": [
            {
                "name": "desktop viewport width",
                "value": "1280 CSS px",
                "rejected_alternative": "1440, the laptop default",
                "why": "1280 is the narrowest width the sidebar still fits at",
            }
        ],
        "tie_breaks": [
            {
                "choice": "a table over a list for the lane results",
                "asymmetry": "operators sort by severity; nobody sorts a list",
            }
        ],
        "accepted_limits": [
            {
                "boundary": "below 320 CSS px",
                "reason": "no device in the product's own analytics is narrower",
            }
        ],
        "holds": [
            {
                "person": "the product owner",
                "act": "print one proof and inspect the foil accent",
                "reason": "no automated check can see a physical finish",
            }
        ],
    }
    payload.update(overrides)
    return payload


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    workspace = make_workspace(db_session, slug="ux-decisions")
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-ux-decide-1",
        title="Review page: show each lane's captures",
    )


def _record(session: Session, ticket: Ticket, **payload) -> None:
    execute_tool(session, RECORD_TOOL, {"ticket_id": ticket.external_id, **payload})


def _held(session: Session, ticket: Ticket) -> str:
    return missing_ux_answers(session, ticket, agent_id=UI_DESIGN_AGENT_ID)


# ---- the new sections are optional on the model, and reach the record ----------------


def test_the_new_sections_are_optional_on_the_model():
    """D3, asserted as the model's own contract rather than inferred.

    Kills the implementation that gets AC10 by making the fields required: this
    fails immediately, before the 194-artifact guard module even runs.
    """
    required = {name for name, field in UxAnswers.model_fields.items() if field.is_required()}

    assert required == set(), required


def test_the_sections_round_trip_through_the_recording_tool(db_session: Session, ticket: Ticket):
    """A field the tool's schema does not accept is a field the stage cannot
    record, however well the model validates it."""
    _record(db_session, ticket, **_ui_output())

    answers = latest_ux_answers(db_session, ticket)
    assert [entry.state for entry in answers.state_copy] == [
        UxState(state) for state in FIVE_STATES
    ]
    assert answers.error_state.draft_survives is True
    assert answers.thresholds[0].rejected_alternative == "1440, the laptop default"
    assert answers.holds[0].person == "the product owner"


def test_a_complete_ui_output_lets_the_design_stage_pass(db_session: Session, ticket: Ticket):
    """The baseline. Without it, every refusal below would also pass against a
    check that holds every design stage forever."""
    _record(db_session, ticket, **_ui_output())

    assert _held(db_session, ticket) == ""


# ---- AC10: the definition of a UI ticket, and the states ----------------------------


def test_a_no_change_output_is_not_asked_for_any_of_it(db_session: Session, ticket: Ticket):
    """AC10's settled definition of "a UI ticket": an output that does NOT carry
    `no_change_reason`. 103 of the 194 recorded records are this form."""
    _record(
        db_session,
        ticket,
        no_change_reason="Control-plane only: no page or component gains a rendered field",
    )

    assert _held(db_session, ticket) == ""


def test_an_output_giving_the_three_answers_and_no_states_is_sent_back(
    db_session: Session, ticket: Ticket
):
    """AC10: "sent back before implement"."""
    _record(db_session, ticket, **THREE_ANSWERS)

    held = _held(db_session, ticket)
    assert held
    assert RECORD_TOOL in held


@pytest.mark.parametrize("omitted", FIVE_STATES)
def test_an_output_missing_any_one_of_the_five_states_is_sent_back(
    db_session: Session, ticket: Ticket, omitted: str
):
    """One parametrisation per state, so the check cannot be satisfied by
    counting entries: five copies of `loading` is not the five states."""
    _record(
        db_session,
        ticket,
        **_ui_output(state_copy=[_state(state) for state in FIVE_STATES if state != omitted]),
    )

    held = _held(db_session, ticket)
    assert held
    assert omitted in held, held


def test_five_duplicate_states_do_not_satisfy_the_five(db_session: Session, ticket: Ticket):
    """Kills the `len(state_copy) >= 5` mutant outright."""
    _record(db_session, ticket, **_ui_output(state_copy=[_state("loading") for _ in range(5)]))

    assert _held(db_session, ticket)


def test_a_state_with_no_literal_copy_is_sent_back(db_session: Session, ticket: Ticket):
    """AC10 asks for the LITERAL copy, not a description of it."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            state_copy=[
                _state("loading", copy=""),
                *[_state(state) for state in FIVE_STATES if state != "loading"],
            ]
        ),
    )

    assert _held(db_session, ticket)


def test_a_state_that_names_no_live_controls_is_sent_back(db_session: Session, ticket: Ticket):
    """ "Waiting for permission…; Cancel remains available" — the second clause
    is the one a surface ships without, and the one an operator needs."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            state_copy=[
                _state("in_flight", live_controls=[]),
                *[_state(state) for state in FIVE_STATES if state != "in_flight"],
            ]
        ),
    )

    assert _held(db_session, ticket)


def test_an_empty_live_controls_list_is_not_the_same_as_saying_none_stay_live(
    db_session: Session, ticket: Ticket
):
    """A state where nothing stays live is a real design answer, and must be
    sayable — otherwise the check forces a false claim. `["none"]`-style
    explicitness is accepted; silence is not."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            state_copy=[
                _state("loading", live_controls=["nothing is interactive while loading"]),
                *[_state(state) for state in FIVE_STATES if state != "loading"],
            ]
        ),
    )

    assert _held(db_session, ticket) == ""


@pytest.mark.parametrize("property_name", ["draft_survives", "retry_offered", "dismissible"])
def test_a_decided_false_error_state_property_is_an_answer(
    db_session: Session, ticket: Ticket, property_name: str
):
    """AC10's four assertable properties: a decided `False` DECIDES one.

    The first half of the pair. lg-code-knowledge-1342 decided its "could not
    check" card must not be dismissible, and a checker that read `False` as
    silence asked it to either claim a Dismiss it must not build or argue its
    way out of the check. `False` is a claim the implementer is held to.
    """
    _record(
        db_session,
        ticket,
        **_ui_output(error_state=_error_state(**{property_name: False})),
    )

    assert _held(db_session, ticket) == ""


@pytest.mark.parametrize("property_name", ["draft_survives", "retry_offered", "dismissible"])
def test_an_unanswered_error_state_property_is_sent_back(
    db_session: Session, ticket: Ticket, property_name: str
):
    """The other half: only the properties nobody answered are owed.

    Omission rather than an explicit `False`, because that is the whole
    distinction — the record is dumped with `exclude_none`, so an undecided
    property is absent from the stored row.
    """
    error_state = _error_state()
    error_state.pop(property_name)
    _record(db_session, ticket, **_ui_output(error_state=error_state))

    held = _held(db_session, ticket)
    assert f"error_state.{property_name}" in held, held


def test_an_error_state_property_declined_in_accepted_limits_with_a_reason_passes(
    db_session: Session, ticket: Ticket
):
    """A design may argue against a property, as lg-code-knowledge-1342 argued its
    "could not check" card must not be dismissible, by naming it as a boundary it
    does not claim, with the reason. Undecided here, since a decided `False`
    passes on its own answer."""
    error_state = _error_state()
    error_state.pop("dismissible")
    _record(
        db_session,
        ticket,
        **_ui_output(
            error_state=error_state,
            accepted_limits=[
                {
                    "boundary": "the error state is NOT dismissible",
                    "reason": "dismissing it leaves a card that reads as no collision",
                }
            ],
        ),
    )

    assert _held(db_session, ticket) == ""


@pytest.mark.parametrize(
    "limit",
    [
        {"boundary": "the error state is NOT dismissible", "reason": ""},
        {"boundary": "retry is not offered", "reason": "a retry cannot differ"},
    ],
    ids=["no-reason", "names-another-property"],
)
def test_an_undecided_property_needs_a_reasoned_limit_naming_it(
    db_session: Session, ticket: Ticket, limit: dict
):
    """The limit is the second way to discharge an UNDECIDED property, so the
    property is omitted here: a decided `False` would pass on its own answer and
    prove nothing about the limit."""
    error_state = _error_state()
    error_state.pop("dismissible")
    _record(
        db_session,
        ticket,
        **_ui_output(error_state=error_state, accepted_limits=[limit]),
    )

    held = _held(db_session, ticket)
    assert "error_state.dismissible" in held, held


def test_a_ui_output_with_no_error_state_block_is_sent_back(db_session: Session, ticket: Ticket):
    _record(db_session, ticket, **_ui_output(error_state=None))

    assert _held(db_session, ticket)


def test_a_known_recovery_must_name_the_destination_it_opens(db_session: Session, ticket: Ticket):
    """AC10's fourth property: "where the cause has a known recovery the control
    names the exact destination it opens"."""
    _record(
        db_session,
        ticket,
        **_ui_output(error_state=_error_state(recovery_destination="somewhere useful")),
    )

    assert _held(db_session, ticket), "a placeholder destination names nothing"


# ---- AC11: argued numbers, accepted limits, holds ------------------------------------


def test_a_threshold_with_no_rejected_alternative_is_refused(db_session: Session, ticket: Ticket):
    """AC11's named refusal, asserted on the pass check rather than the model."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            thresholds=[
                {
                    "name": "desktop viewport width",
                    "value": "1280 CSS px",
                    "rejected_alternative": "",
                    "why": "it is the narrowest width the sidebar fits at",
                }
            ]
        ),
    )

    held = _held(db_session, ticket)
    assert held
    assert "1280" in held or "desktop viewport width" in held, held


def test_a_threshold_whose_rejected_alternative_carries_no_reason_is_refused(
    db_session: Session, ticket: Ticket
):
    """ "states the alternative it rejected AND WHY". Kills the mutant that
    checks only that the alternative field is non-empty."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            thresholds=[
                {
                    "name": "desktop viewport width",
                    "value": "1280 CSS px",
                    "rejected_alternative": "1440",
                    "why": "",
                }
            ]
        ),
    )

    assert _held(db_session, ticket)


def test_a_tie_break_that_names_no_asymmetry_is_refused(db_session: Session, ticket: Ticket):
    _record(
        db_session,
        ticket,
        **_ui_output(tie_breaks=[{"choice": "a table over a list", "asymmetry": ""}]),
    )

    assert _held(db_session, ticket)


def test_an_accepted_limit_with_no_reason_is_refused(db_session: Session, ticket: Ticket):
    _record(
        db_session,
        ticket,
        **_ui_output(accepted_limits=[{"boundary": "below 320 CSS px", "reason": ""}]),
    )

    assert _held(db_session, ticket)


@pytest.mark.parametrize("blank", ["person", "act", "reason"])
def test_a_hold_that_does_not_name_the_person_the_act_and_the_reason_is_refused(
    db_session: Session, ticket: Ticket, blank: str
):
    """AC11: a `holds` entry "names the person, the act and the reason". A hold
    with no named person is a release hold nobody owns."""
    hold = {
        "person": "the product owner",
        "act": "print one proof and inspect the foil accent",
        "reason": "no automated check can see a physical finish",
    }
    hold[blank] = ""
    _record(db_session, ticket, **_ui_output(holds=[hold]))

    assert _held(db_session, ticket), blank


def test_an_output_with_no_thresholds_limits_or_holds_still_passes(
    db_session: Session, ticket: Ticket
):
    """AC11's sections are conditional, not mandatory: a design that argues no
    number, claims every boundary, and needs nobody's hands is a real design.

    This is the test that stops the check from becoming a form everyone fills
    with placeholders — which is how the three free-text answers failed before.
    """
    _record(
        db_session,
        ticket,
        **_ui_output(thresholds=[], tie_breaks=[], accepted_limits=[], holds=[]),
    )

    assert _held(db_session, ticket) == ""


# ---- scoping -------------------------------------------------------------------------


def test_no_other_agent_is_asked_for_the_design_sections(db_session: Session, ticket: Ticket):
    """`missing_ux_answers` is scoped to the design agent and must stay so."""
    _record(db_session, ticket, **THREE_ANSWERS)

    for agent_id in ("planner", "spec", "backend_implementer", "visual_qa"):
        assert missing_ux_answers(db_session, ticket, agent_id=agent_id) == "", agent_id


# =====================================================================================
# lg-carry-product-2709. Everything below is R1, R3, R4, R5, R6 and R8.
#
# The new symbols are reached as `ux_answers.X` on purpose — see the module
# docstring. An `AttributeError: module 'loregarden.services.ux_answers' has no
# attribute 'SurfaceMode'` is the red this stage wants; a collection error that
# also hides the 30 tests above is not.
# =====================================================================================


def _ui_output_without(*names: str) -> dict:
    """A complete UI design output with `names` OMITTED.

    Omission, not an explicit `None`: R4 and R6 are about an output that says
    nothing, and a tool argument of `null` is a different claim the handler may
    read differently.
    """
    output = _ui_output()
    for name in names:
        output.pop(name)
    return output


def _design_field(name: str):
    """One of the new design fields on the model, or fail naming it.

    Every test below goes through here rather than through a top-level import,
    so a missing field fails ONE test with the field's own name in the message.
    """
    field = UxAnswers.model_fields.get(name)
    assert field is not None, (
        f"`UxAnswers` has no {name!r} field. lg-carry-product-2709 adds "
        f"{', '.join(NEW_DESIGN_FIELDS)}, every one of them optional on the model."
    )
    return field


# ---- R1: the record names the files it governs ---------------------------------------


def test_the_record_names_the_primary_and_related_targets_it_governs(
    db_session: Session, ticket: Ticket
):
    """R1. A field the recording tool's schema does not accept is a field the
    design stage cannot record, however well the model validates it — so this
    goes through the tool, not through `model_validate`."""
    _record(db_session, ticket, **_ui_output())

    answers = latest_ux_answers(db_session, ticket)
    assert answers.primary_target == "client/src/pages/Review.tsx"
    assert answers.related_targets == ["client/src/components/review/LaneRow.tsx"]


def test_a_ui_output_that_names_no_primary_target_is_sent_back_with_it_named(
    db_session: Session, ticket: Ticket
):
    """R1: "is refused by `missing_ux_answers` WITH THE OMISSION NAMED".

    Asserting the field name is in the message, not merely that something was
    held, is what stops the refusal becoming an undiagnosable "output
    incomplete" the design stage cannot act on.
    """
    _record(db_session, ticket, **_ui_output(primary_target=""))

    held = _held(db_session, ticket)
    assert held
    assert "primary_target" in held, held


def test_a_second_surface_goes_in_related_targets_rather_than_sharding_the_record(
    db_session: Session, ticket: Ticket
):
    """S-1, settled by the spec stage: there stays ONE record per ticket.

    Kills the reading that "keyed to the source file" means one record per
    surface — which would need all four latest-wins readers moved first.
    """
    _record(
        db_session,
        ticket,
        **_ui_output(
            related_targets=[
                "client/src/components/review/LaneRow.tsx",
                "client/src/components/review/LaneDetail.tsx",
            ]
        ),
    )

    assert _held(db_session, ticket) == ""
    rows = db_session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.UX_ANSWERS
        )
    ).all()
    assert len(rows) == 1, "two surfaces are two related_targets on one record, not two records"


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/Users/jacob/loregarden/client/src/pages/Review.tsx", id="absolute"),
        pytest.param("../other-repo/client/src/pages/Review.tsx", id="parent-escape"),
        pytest.param("client/../../etc/passwd", id="parent-escape-inside"),
        pytest.param("https://github.com/x/y/blob/main/Review.tsx", id="url-scheme"),
        pytest.param("file:///client/src/pages/Review.tsx", id="file-scheme"),
        pytest.param("C:\\loregarden\\client\\src\\pages\\Review.tsx", id="windows-drive"),
        pytest.param("~/loregarden/client/src/pages/Review.tsx", id="home-relative"),
    ],
)
def test_a_primary_target_that_is_not_repo_relative_is_sent_back(
    db_session: Session, ticket: Ticket, path: str
):
    """R1's shape rule, one parametrisation per way of leaving the repository.

    `path_claims._repo_relative` refuses a leading `/` or `~` and a `..`
    segment; R1 names a scheme and a drive letter as well. One case each, so a
    guard that catches only the leading slash fails on the five it misses
    rather than passing on the one it caught.
    """
    _record(db_session, ticket, **_ui_output(primary_target=path))

    held = _held(db_session, ticket)
    assert held, f"{path!r} is not repo-relative and must be refused"
    assert "primary_target" in held, held


def test_a_related_target_that_is_not_repo_relative_is_sent_back(
    db_session: Session, ticket: Ticket
):
    """Kills the guard applied to `primary_target` alone: R1 shape-validates both."""
    _record(
        db_session,
        ticket,
        **_ui_output(related_targets=["/etc/passwd"]),
    )

    assert _held(db_session, ticket)


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("client/src/pages/NotBuiltYet.tsx", id="not-on-disk"),
        pytest.param("./client/src/pages/Review.tsx", id="dot-slash-prefix"),
        pytest.param("server/loregarden/services/ux_answers.py", id="a-server-file"),
        pytest.param("client/src/components/review/", id="a-directory"),
    ],
)
def test_a_repo_relative_path_is_accepted_even_when_nothing_is_there_yet(
    db_session: Session, ticket: Ticket, path: str
):
    """R1: "a path not yet on disk is accepted, because the design stage runs
    before implement".

    This is the mutation that passes every refusal test above and still breaks
    the stage: adding `Path(path).exists()` to the guard. The design stage names
    the file it is about BEFORE the implementer writes it, so an existence check
    refuses every honest design on a new surface.
    """
    _record(db_session, ticket, **_ui_output(primary_target=path))

    assert _held(db_session, ticket) == "", f"{path!r} is an honest repo-relative target"


def test_a_no_change_output_owes_no_primary_target(db_session: Session, ticket: Ticket):
    """R1 holds "a UI design output — one carrying no `no_change_reason`" to it,
    and nothing else. 103 of the 194 recorded rows carry the waiver."""
    _record(
        db_session,
        ticket,
        no_change_reason="Control-plane only: no page or component gains a rendered field",
    )

    assert _held(db_session, ticket) == ""


# ---- R3: the mode vocabulary is exactly four words -----------------------------------


def test_the_surface_mode_vocabulary_is_exactly_four_words():
    """R3, asserted BY EQUALITY so a fifth term fails rather than passing silently.

    A `>=` assertion here is the whole defect: a fifth mode is a product
    decision that arrives as its own ticket, and a subset assertion would let
    one be invented in an implementation round.
    """
    mode = getattr(ux_answers, "SurfaceMode", None)
    assert mode is not None, "lg-carry-product-2709 R3 adds `SurfaceMode` to services.ux_answers"

    assert {member.value for member in mode} == {"persuade", "operate", "read", "experience"}


def test_a_surface_mode_is_a_str_enum_so_a_stored_row_reads_back():
    """The record is stored as JSON and re-validated. A plain `Enum` serialises
    as something `model_validate` cannot read back, which `latest_ux_answers`
    turns into a raise on the row this module just wrote."""
    mode = ux_answers.SurfaceMode

    assert mode.OPERATE == "operate"
    assert mode("read") is mode.READ


def test_a_fifth_mode_is_refused_by_the_enum_itself():
    """R3: "a fifth value is refused by the enum itself" — not by a validator
    somewhere that a second code path can skip."""
    with pytest.raises(ValueError):
        ux_answers.SurfaceMode("delight")


# ---- R4: an unnamed mode is owed back, never defaulted -------------------------------


def test_the_mode_has_no_default_of_operate():
    """R4's named mutation. A default of `operate` makes every unnamed mode read
    as an operator surface — and loregarden's own surfaces all being `operate`
    is exactly what makes that default look harmless and silence every refusal
    in R5."""
    field = _design_field("mode")

    assert field.get_default(call_default_factory=True) is None
    assert UxAnswers(no_change_reason="x" * 25).mode is None


def test_a_ui_output_naming_no_mode_is_sent_back_with_the_mode_named(
    db_session: Session, ticket: Ticket
):
    _record(db_session, ticket, **_ui_output_without("mode"))

    held = _held(db_session, ticket)
    assert held
    assert "mode" in held, held


@pytest.mark.parametrize("mode", ["persuade", "operate", "read", "experience"])
def test_every_one_of_the_four_modes_is_accepted(db_session: Session, ticket: Ticket, mode: str):
    """Kills the implementation that only ever accepts `operate` because every
    loregarden surface is one. Each non-operate mode is recorded without the
    operate restraint, which R5 says it does not owe."""
    output = _ui_output(mode=mode)
    if mode != "operate":
        output["signature_move"] = []
        output["standard_components"] = []
    _record(db_session, ticket, **output)

    assert _held(db_session, ticket) == "", mode
    assert latest_ux_answers(db_session, ticket).mode is ux_answers.SurfaceMode(mode)


def test_a_no_change_output_owes_no_mode(db_session: Session, ticket: Ticket):
    """R4: "`_undecided` owes nothing for it". The lane half — that
    `visual_qa_environment_fault` agrees about the same ticket — is proven in
    `test_visual_qa_lane_holds.py`, where the workspace exists.

    `_undecided` answers a `_Undecided` rather than a bare list since
    lg-carry-product-3361, which carries an unreadable library's reason up to the
    one caller holding the `Ticket` to record it against. The assertion is
    unchanged in what it checks — this output owes nothing — and now also says
    the second field is empty: a no-change output has no surface, so the
    component check was never owed and there is no refusal to report.
    """
    _record(
        db_session,
        ticket,
        no_change_reason="Adds a server-side validator; nothing on screen moves at all",
    )

    undecided = ux_answers._undecided(db_session, latest_ux_answers(db_session, ticket))

    assert undecided.owed == ()
    assert undecided.catalog_unread_reason == ""


# ---- R5: on an operate surface the mode is a restraint -------------------------------


def test_an_operate_surface_that_names_no_signature_move_is_sent_back(
    db_session: Session, ticket: Ticket
):
    _record(db_session, ticket, **_ui_output(signature_move=[]))

    held = _held(db_session, ticket)
    assert held
    assert "signature_move" in held, held


def test_an_operate_surface_that_names_two_signature_moves_is_sent_back(
    db_session: Session, ticket: Ticket
):
    """R5: "one non-empty move, AT MOST ONE". The surveyed rule is that the
    world lends "type, palette, density, and ONE signature move"; two is the
    restraint not being one."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            signature_move=[
                "the lane strip's severity gradient",
                "an animated verdict stamp on the review row",
            ]
        ),
    )

    held = _held(db_session, ticket)
    assert held
    assert "signature_move" in held, held


def test_an_operate_surface_whose_one_signature_move_is_empty_is_sent_back(
    db_session: Session, ticket: Ticket
):
    """Kills the `len(signature_move) == 1` mutant: `[""]` has length one and
    names nothing."""
    _record(db_session, ticket, **_ui_output(signature_move=[""]))

    assert _held(db_session, ticket)


def test_an_operate_surface_with_no_standard_components_is_sent_back(
    db_session: Session, ticket: Ticket
):
    """R5's third refusal, and the buildability test's own words: "a comp an
    engineer could not build from the platform's standard components is a
    picture of the tool, not the tool"."""
    _record(db_session, ticket, **_ui_output(standard_components=[]))

    held = _held(db_session, ticket)
    assert held
    assert "standard_components" in held, held


def test_the_refusal_names_which_of_the_three_it_is(db_session: Session, ticket: Ticket):
    """R5: "refused … NAMING WHICH OF THE THREE IT IS".

    Kills one refusal string covering all three. A stage told "the operate
    restraint is not satisfied" has to guess which of three fields to fix.
    """
    _record(db_session, ticket, **_ui_output(signature_move=[], standard_components=[]))

    held = _held(db_session, ticket)
    assert "signature_move" in held, held
    assert "standard_components" in held, held


def test_a_signature_move_is_not_judged_on_whether_it_is_a_good_one(
    db_session: Session, ticket: Ticket
):
    """S-3, settled by the spec stage: shape only.

    A vacuous move is accepted here and judged by the visual lane, because no
    model can hold "is this a good move". This test is what stops the check
    growing a quality heuristic that refuses honest designs.
    """
    _record(db_session, ticket, **_ui_output(signature_move=["x"]))

    assert _held(db_session, ticket) == ""


@pytest.mark.parametrize("mode", ["persuade", "read", "experience"])
def test_a_non_operate_surface_is_not_asked_for_the_operate_restraint(
    db_session: Session, ticket: Ticket, mode: str
):
    """R5 branches on `mode is SurfaceMode.OPERATE` and on nothing else.

    Kills the restraint applied to every mode, which would hold every
    `persuade` and `experience` surface on a rule the survey says is Operate's
    alone — the same instruction inverts across modes.
    """
    _record(db_session, ticket, **_ui_output(mode=mode, signature_move=[], standard_components=[]))

    assert _held(db_session, ticket) == "", mode


# ---- R6: the authority bound ---------------------------------------------------------


def test_the_global_system_effect_vocabulary_is_exactly_two_words():
    """R6, by equality for the same reason as R3."""
    effect = getattr(ux_answers, "GlobalSystemEffect", None)
    assert effect is not None, "R6 adds `GlobalSystemEffect` to services.ux_answers"

    assert {member.value for member in effect} == {"scoped_adaptation", "changes_global_system"}


def test_a_third_effect_is_refused_by_the_enum_itself():
    with pytest.raises(ValueError):
        ux_answers.GlobalSystemEffect("partially_scoped")


def test_the_authority_bound_has_no_default_so_silence_is_not_an_answer():
    """R6: "neither silence nor a one-word note is read as either answer".

    A default of `scoped_adaptation` is the dangerous one: the survey's whole
    point is that a per-surface decision which does not say whether it changes
    the global system WILL BE READ as changing it by the next agent that finds
    it. A default makes the silent case claim the opposite, just as quietly.
    """
    field = _design_field("global_system_effect")

    assert field.get_default(call_default_factory=True) is None


def test_a_ui_output_that_omits_the_authority_bound_is_sent_back_with_it_named(
    db_session: Session, ticket: Ticket
):
    _record(db_session, ticket, **_ui_output_without("global_system_effect"))

    held = _held(db_session, ticket)
    assert held
    assert "global_system_effect" in held, held


@pytest.mark.parametrize("effect", ["scoped_adaptation", "changes_global_system"])
def test_either_answer_to_the_authority_bound_is_accepted(
    db_session: Session, ticket: Ticket, effect: str
):
    """Only silence is refused. Kills the guard that refuses
    `changes_global_system` outright — a surface that really does change the
    global system must be able to say so, or the honest answer is unsayable and
    the field records only the convenient one."""
    _record(db_session, ticket, **_ui_output(global_system_effect=effect))

    assert _held(db_session, ticket) == "", effect


def test_the_notes_bar_is_min_waiver_and_is_the_same_twenty_characters():
    """R6 pins the bar to `MIN_WAIVER` (20) rather than to a new number, because
    the note has `no_change_reason`'s job: carrying a real reason."""
    assert ux_answers.MIN_WAIVER == 20


@pytest.mark.parametrize(
    ("note", "refused"),
    [
        pytest.param("", True, id="silence"),
        pytest.param("scoped", True, id="one-word"),
        pytest.param("a" * 19, True, id="nineteen-characters"),
        pytest.param("a" * 20, False, id="exactly-twenty-characters"),
        pytest.param("a" * 21, False, id="twenty-one-characters"),
    ],
)
def test_the_note_is_refused_below_min_waiver_and_accepted_at_it(
    db_session: Session, ticket: Ticket, note: str, refused: bool
):
    """Both sides of the boundary, so an off-by-one (`>` for `>=`) fails.

    One parametrisation only above the bar would pass against `len(note) > 20`,
    which refuses the exactly-20 note `MIN_WAIVER` is named for.
    """
    _record(db_session, ticket, **_ui_output(global_system_note=note))

    held = _held(db_session, ticket)
    if refused:
        assert held, note
        assert "global_system_note" in held, held
    else:
        assert held == "", held


def test_a_no_change_output_owes_no_authority_bound(db_session: Session, ticket: Ticket):
    """R2's half of R6: `missing_ux_answers` adds no refusal for a waiver."""
    _record(
        db_session,
        ticket,
        no_change_reason="Control-plane only; the global design system is untouched",
    )

    assert _held(db_session, ticket) == ""


# ---- R8: the amendment is one writer, and cannot edit the contract -------------------


def _built(**overrides) -> dict:
    payload = {
        "recorded_from": "client/src/pages/Review.tsx",
        "measured_values": [
            {"name": "content max width", "value": "90rem"},
            {"name": "body type", "value": "13px/1.5"},
        ],
        "disposition": "ship",
        "requested_fixes": [],
        "standard_components_only": True,
        "non_standard_found": [],
    }
    payload.update(overrides)
    return payload


def _amend(session: Session, ticket: Ticket, **overrides):
    built = ux_answers.BuiltSurface.model_validate(_built(**overrides))
    return ux_answers.amend_with_built_surface(session, ticket, built)


def test_the_amendment_takes_the_built_block_and_nothing_else():
    """R8: "It accepts no design field."

    Asserted on the SIGNATURE, which is the only place it can be asserted
    before an implementation exists to be called wrongly. A `mode=` or
    `**overrides` parameter here is the lane editing the contract it reports
    on, which is the entire reason `ux_answers` is a writer-owned kind.
    """
    amend = getattr(ux_answers, "amend_with_built_surface", None)
    assert amend is not None, "R8 adds `amend_with_built_surface` to services.ux_answers"

    parameters = inspect.signature(amend).parameters
    assert list(parameters) == ["session", "ticket", "built"], list(parameters)
    assert not any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    ), "a **kwargs here lets the lane pass a design field after all"


def test_the_amendment_copies_every_design_field_verbatim(db_session: Session, ticket: Ticket):
    """R8: "copies every design field verbatim".

    Compared FIELD BY FIELD against the design row rather than on two or three
    spot checks, so a field the amendment silently drops — which is how the
    lane would quietly erase a contract it reports on — fails here.
    """
    _record(db_session, ticket, **_ui_output())
    before = latest_ux_answers(db_session, ticket)

    _amend(db_session, ticket)

    after = latest_ux_answers(db_session, ticket)
    carried = {name for name in UxAnswers.model_fields if name not in {"built_surface", "revision"}}
    for name in sorted(carried):
        assert getattr(after, name) == getattr(before, name), name


def test_the_amendment_sets_the_built_surface_and_bumps_the_revision(
    db_session: Session, ticket: Ticket
):
    _record(db_session, ticket, **_ui_output())
    before = latest_ux_answers(db_session, ticket)

    _amend(db_session, ticket)

    after = latest_ux_answers(db_session, ticket)
    assert after.built_surface is not None
    assert after.built_surface.disposition == "ship"
    assert after.revision == before.revision + 1


def test_the_amendment_appends_a_row_rather_than_editing_the_design_output(
    db_session: Session, ticket: Ticket
):
    """Artifacts are append-only rows and `attach_artifact` has no update path.

    The design output must stay readable after the amendment: it is the record
    of what was PROMISED, and an amendment that overwrote it would leave nobody
    able to see whether the surface kept its contract — which is the whole
    point of holding both at one address.
    """
    _record(db_session, ticket, **_ui_output())

    _amend(db_session, ticket)

    rows = db_session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.UX_ANSWERS)
        .order_by(Artifact.created_at)
    ).all()
    assert len(rows) == 2, "the amendment is a new row, not an edit"
    assert "built_surface" not in (rows[0].content_json or "")


def test_the_amendment_raises_when_the_ticket_has_no_design_record(
    db_session: Session, ticket: Ticket
):
    """R8: "raises when there is none".

    Returning None, or minting a record with only a built block, would let the
    lane write the first `ux_answers` row a ticket ever had — a record a reader
    judges it by, with no design output behind it.
    """
    with pytest.raises(ValueError):
        _amend(db_session, ticket)

    assert latest_ux_answers(db_session, ticket) is None


def test_amending_twice_bumps_the_revision_each_time(db_session: Session, ticket: Ticket):
    """A lane that re-records after fixing its own findings amends again."""
    _record(db_session, ticket, **_ui_output())

    _amend(db_session, ticket)
    _amend(db_session, ticket, disposition="ship_with_fixes", requested_fixes=["raise the gutter"])

    latest = latest_ux_answers(db_session, ticket)
    assert latest.revision == 2
    assert latest.built_surface.requested_fixes == ["raise the gutter"]


def test_the_amendment_still_satisfies_the_design_stage_check(db_session: Session, ticket: Ticket):
    """The amended row is the one the four readers now read.

    An amendment that dropped a design field would pass every test above that
    looks only at the built block, and then hold the design stage on a ticket
    whose design output was complete when it was written.
    """
    _record(db_session, ticket, **_ui_output())
    _amend(db_session, ticket)

    assert _held(db_session, ticket) == ""


def test_the_design_recording_tool_cannot_write_a_built_surface_or_a_revision(
    db_session: Session, ticket: Ticket
):
    """The other direction of R8's one-writer rule.

    `loregarden_record_ux_answers` is the DESIGN stage's door. If it accepted
    `built_surface` the design agent could mint its own as-built block, and
    `missing_visual_qa_result`'s new hold would clear with nobody having looked.
    """
    schema = operation_tool_schema(RECORD_TOOL)["properties"]

    assert "built_surface" not in schema
    assert "revision" not in schema


def test_the_design_recording_tool_accepts_every_new_design_field():
    """And the matching positive: a field the model validates that the tool's
    schema does not list is a field the design stage is held to and cannot
    send."""
    schema = operation_tool_schema(RECORD_TOOL)["properties"]

    assert set(NEW_DESIGN_FIELDS) <= set(schema), sorted(set(NEW_DESIGN_FIELDS) - set(schema))


# ---- the break pass: implementations that pass everything above ----------------------


def test_an_empty_related_target_is_sent_back(db_session: Session, ticket: Ticket):
    """`related_targets=[""]` has length one and names no file.

    The model strips whitespace, so a blank `primary_target` collapses to "" and
    the R1 omission test catches it. A blank LIST ENTRY does not collapse: a
    guard written as `if answers.related_targets and not all(...)` over a
    truthiness check passes it, and the record then claims to govern a file
    whose name is the empty string.
    """
    _record(db_session, ticket, **_ui_output(related_targets=[""]))

    assert _held(db_session, ticket)


def test_a_mode_outside_the_four_words_is_refused_when_it_is_RECORDED(
    db_session: Session, ticket: Ticket
):
    """R3's enum refusal, reached through the door an agent actually uses.

    The enum refusing `SurfaceMode("delight")` proves nothing about the tool: if
    the handler passes `mode` as a bare string into a `str` field, or catches the
    ValidationError and stores the record anyway, a fifth mode reaches the
    database and `latest_ux_answers` then raises on it for every later reader.
    Refused on write, as every other rule in this module is.
    """
    with pytest.raises(ValueError) as caught:
        _record(db_session, ticket, **_ui_output(mode="delight"))

    assert ticket.external_id in str(caught.value)
    assert latest_ux_answers(db_session, ticket) is None


def test_an_authority_bound_outside_the_two_words_is_refused_when_it_is_recorded(
    db_session: Session, ticket: Ticket
):
    """The same door, for R6's vocabulary."""
    with pytest.raises(ValueError):
        _record(db_session, ticket, **_ui_output(global_system_effect="partially_scoped"))

    assert latest_ux_answers(db_session, ticket) is None


def test_the_amendment_amends_this_tickets_record_and_leaves_another_alone(
    db_session: Session, ticket: Ticket
):
    """The mutation `latest_ux_answers` invites once it stops being `.first()`.

    R9 turns one row read into every row read and a max in Python. An
    implementation that drops the `Artifact.ticket_id ==` clause while doing it
    passes every tie-break test — they all use one ticket — and then lets one
    ticket's amendment satisfy another ticket's visual lane, which is the exact
    failure `ux_answers` is a writer-owned kind to prevent.
    """
    other = make_ticket(
        db_session,
        workspace_id=ticket.workspace_id,
        external_id="lg-ux-decide-2",
        title="Another ticket with its own surface",
    )
    _record(db_session, ticket, **_ui_output())
    _record(db_session, other, **_ui_output(primary_target="client/src/pages/Other.tsx"))

    _amend(db_session, ticket)

    assert latest_ux_answers(db_session, ticket).built_surface is not None
    assert latest_ux_answers(db_session, other).built_surface is None
    assert latest_ux_answers(db_session, other).revision == 0


# ---- a re-recorded design output outranks the amendment it replaces -------------------


def test_a_design_output_recorded_after_an_amendment_is_the_one_read(
    db_session: Session, ticket: Ticket
):
    """Every writer of the kind, in the order that stranded blob-sprite-studio-224:
    a design output, the visual lane's amendments, then the design stage
    re-recording. The re-recorded output must be what readers and the design
    hold see, not the amendment ranked above it."""
    _record(db_session, ticket, **_ui_output())
    _amend(db_session, ticket)
    _amend(db_session, ticket)
    amended = latest_ux_answers(db_session, ticket)

    reason = "Sprite-sheet data only; no page or component in this repo changes."
    _record(db_session, ticket, no_change_reason=reason)

    latest = latest_ux_answers(db_session, ticket)
    assert latest.no_change_reason == reason
    assert latest.revision == amended.revision + 1
    assert _held(db_session, ticket) == ""
