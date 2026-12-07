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
"""

from __future__ import annotations

import pytest
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.mcp.ux_answers_tools import HANDLERS
from loregarden.models.domain import Ticket
from loregarden.services.ux_answers import UxAnswers, UxState, latest_ux_answers, missing_ux_answers
from sqlmodel import Session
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


def _ui_output(**overrides) -> dict:
    """A design output for a UI ticket that satisfies AC10 and AC11."""
    payload = {
        **THREE_ANSWERS,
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
    HANDLERS[RECORD_TOOL](session, {"ticket_id": ticket.external_id, **payload})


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
def test_an_error_state_that_does_not_claim_a_required_property_is_sent_back(
    db_session: Session, ticket: Ticket, property_name: str
):
    """AC10's four assertable properties for the error state. A `False` here is
    a design that drops the operator's draft, offers no retry, or cannot be
    dismissed — each one of which the criterion forbids."""
    _record(
        db_session,
        ticket,
        **_ui_output(error_state=_error_state(**{property_name: False})),
    )

    held = _held(db_session, ticket)
    assert held
    assert property_name.split("_")[0] in held.lower(), held


def test_an_error_state_property_declined_in_accepted_limits_with_a_reason_passes(
    db_session: Session, ticket: Ticket
):
    """A design may argue against a property, as lg-code-knowledge-1342 argued its
    "could not check" card must not be dismissible, by naming it as a boundary it
    does not claim, with the reason."""
    _record(
        db_session,
        ticket,
        **_ui_output(
            error_state=_error_state(dismissible=False),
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
def test_a_declined_property_needs_a_reasoned_limit_naming_it(
    db_session: Session, ticket: Ticket, limit: dict
):
    _record(
        db_session,
        ticket,
        **_ui_output(error_state=_error_state(dismissible=False), accepted_limits=[limit]),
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
