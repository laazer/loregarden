"""UX-2 and UX-3 — re-choosing an archetype is an operation, and its four refusals.

lg-construction-view-2895. The one act an operator can perform on this ticket.
It is an operation (`Effect.WRITE`, `OperationId.INITIATIVE_ARCHETYPE_SET`,
reachable over MCP, CLI and REST through `run_operation`) and never a
`TicketPatch` field, for the reason `operations/conceptual.py:1-7` already
records about `is_conceptual`: a patch field is reachable from every bulk ticket
edit and every agent's `loregarden_update_ticket` call, which is the opposite of
"does not change when pieces are added; changing it is an explicit operator
action".

THREE PATCH SURFACES refuse it, and they refuse it three different ways, which
is why there is one test each rather than one test with three call sites:

  loregarden_update_ticket   `refuse_archetype_patch` in `mcp/ticket_edit_tools.py`
  loregarden_create_ticket   the SAME function, unconditionally — unlike
                             `is_conceptual`, `archetype` is not a create-time
                             value, since a new initiative has no pieces
  REST PATCH                 `extra="forbid"` on the patch model, which needs a
                             test and not an edit

`TicketUpdateArgs` is `extra="ignore"`, which is why the MCP refusal is
load-bearing rather than belt-and-braces: absence alone silently DROPS the key
there and answers 200 to a write it discarded.

UX-3 — THE FOUR SENTENCES ARE COPY, tested literally. Each is one sentence
naming the condition that failed and what to do next, raised as `ValueError`
BEFORE anything is assigned so `run_operation` answers 400 carrying it verbatim
(the shape of `services/conceptual_transitions.py:228-235`).
lg-construction-view-2896 shows them inline and in a toast UNCHANGED, so if you
reword one, reword the criterion too — otherwise the surface and the criterion
drift and the surface paraphrases a 400, which is how the two diverge.

THE ORDER IS FIXED at (c) unknown name, (b) not an initiative, (d) nothing to
shape, (a) same archetype. Each is tested in isolation, plus one payload
tripping two conditions showing the earlier one wins. The operation's
`archetype` argument is typed `str` AND NOT THE ENUM, so (c) is a 400 carrying
the sentence and never a pydantic 422 in pydantic's own wording — the same
reasoning `operations/conceptual.py:1-19` records for `validation_reference`.

NO WRITTEN REASON IS REQUIRED. A call naming only the initiative and the
archetype succeeds; `reason` is optional and recorded on the domain event when
given. This is a departure from the plan's B3 (which followed
`mark_conceptual`): UX-3 fixes the copy at FOUR sentences, and a required reason
needs a fifth that -2896 has no copy for.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.core.event_bus import EventBus
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import EventType, StructureArchetype, Ticket, TicketState
from loregarden.services.archetype_choice import choose_archetype, set_archetype
from loregarden.services.operations import (
    OPERATIONS,
    Caller,
    Effect,
    OperationId,
    Transport,
    run_operation,
)
from loregarden.services.seed import seed_database
from sqlmodel import Session

# Sentence (b) is imported rather than re-spelled: AC-3c asserts the SAME
# sentence from both writers, so a second copy of the expected text here
# would let the two suites drift into two wordings while both stayed green.
from tests.archetype_shapes import NOT_AN_INITIATIVE, plant
from tests.factories import make_workspace_ticket

CHOICE_MODULE = (
    Path(__file__).resolve().parents[1] / "loregarden" / "services" / "archetype_choice.py"
)

#: UX-3's four sentences, as templates. Interpolated, never paraphrased.
SAME_ARCHETYPE = (
    "{external_id} is already {chosen}, so nothing changed; one record per choice "
    "means a no-op would overwrite who chose it and when"
)
UNKNOWN_NAME = (
    "`{name}` is not one of the archetypes this phase ships; choose Tower, Bridge or Village"
)
NOTHING_TO_SHAPE = (
    "{external_id} has no pieces in its subtree, so there is no structure to re-shape; "
    "its archetype is chosen when its first piece is added"
)


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def _bridge_initiative(session: Session, external_id: str):
    """An initiative the classifier answers BRIDGE for, with its choice stored."""
    planted = plant(
        session,
        external_id=external_id,
        assemblies={"A": ["a1"], "B": ["b1"], "C": ["c1"]},
        edges=(("c1", "a1"), ("c1", "b1")),
    )
    decided = choose_archetype(session, planted.initiative)
    assert decided.archetype is StructureArchetype.BRIDGE
    assert decided.stored is True
    session.refresh(planted.initiative)
    return planted


def _events(session: Session, ticket: Ticket) -> list[dict]:
    """This initiative's archetype changes, oldest first, payloads parsed.

    Read back through `EventBus.list_recent` — the same path the ticket's
    history reads — rather than by querying the table, so an event written in a
    shape the history cannot read is a failure here too.
    """
    rows = EventBus().list_recent(
        session,
        ticket_id=ticket.id,
        types=(EventType.INITIATIVE_ARCHETYPE_CHANGED,),
        limit=50,
    )
    return [json.loads(row.payload_json) for row in reversed(rows)]


# --------------------------------------------------------------------------- #
# UX-2 — it is an operation, on every transport
# --------------------------------------------------------------------------- #


def test_the_operation_is_declared_as_a_write_on_every_transport():
    operation = OPERATIONS[OperationId.INITIATIVE_ARCHETYPE_SET]
    assert operation.effect is Effect.WRITE
    # No transport is listed unavailable, so `test_operations.py`'s own binding
    # census requires each of the three to be bound — which is how REST gets a
    # route and MCP gets a tool without this file naming either by hand.
    assert operation.unavailable_on == {}


def test_the_mcp_tool_id_is_registered():
    assert McpTool.SET_INITIATIVE_ARCHETYPE.value == "loregarden_set_initiative_archetype"


def test_the_archetype_argument_is_typed_str_and_not_the_enum():
    # UX-3's reason, in one row: a typed field would be refused by pydantic as a
    # 422 in ITS wording, where the operator needs sentence (c) as a 400.
    field = OPERATIONS[OperationId.INITIATIVE_ARCHETYPE_SET].args.model_fields["archetype"]
    assert field.annotation is str


@pytest.mark.parametrize(
    ("transport", "actor"),
    [(Transport.MCP, "agent"), (Transport.CLI, "agent"), (Transport.REST, "operator")],
)
def test_every_transport_names_both_ends_of_the_move(
    db_session: Session, transport: Transport, actor: str
):
    planted = _bridge_initiative(db_session, f"init-arch-op-{transport.value}")
    reply = run_operation(
        db_session,
        OperationId.INITIATIVE_ARCHETYPE_SET,
        {"ticket_id": planted.initiative.external_id, "archetype": "village"},
        Caller(transport=transport),
    )
    expected = f"{planted.initiative.external_id}: Bridge -> Village, chosen by {actor}"
    # Carried on ALL THREE transports, so the operator can read back what they
    # changed without a second call. REST additionally carries the ticket
    # detail, which is why the reply is searched rather than compared whole.
    assert expected in json.dumps(reply, default=str)


def test_an_unchosen_previous_renders_as_unchosen(db_session: Session):
    # UX-2's wording for the NULL column: `previous` is "unchosen", not "None",
    # not "" and not the archetype the classifier would have answered.
    planted = plant(
        db_session,
        external_id="init-arch-op-unchosen",
        assemblies={"A": ["a1", "a2"]},
    )
    changed = set_archetype(db_session, planted.initiative, archetype="bridge", actor="operator")
    assert changed.summary == ("init-arch-op-unchosen: unchosen -> Bridge, chosen by operator")
    assert changed.previous is None
    assert changed.chosen is StructureArchetype.BRIDGE


def test_the_explicit_action_bumps_the_revision_and_records_one_event(
    db_session: Session,
):
    planted = _bridge_initiative(db_session, "init-arch-op-event")
    before = planted.initiative.revision
    set_archetype(
        db_session,
        planted.initiative,
        archetype="village",
        actor="operator",
        reason="the integration point moved",
    )
    db_session.refresh(planted.initiative)
    assert planted.initiative.revision == before + 1
    assert planted.initiative.archetype is StructureArchetype.VILLAGE
    events = _events(db_session, planted.initiative)
    assert len(events) == 1
    payload = events[0]
    assert payload.get("actor") == "operator"
    assert payload.get("reason") == "the integration point moved"
    assert payload.get("previous") == StructureArchetype.BRIDGE.value
    assert payload.get("chosen") == StructureArchetype.VILLAGE.value


def test_no_written_reason_is_required(db_session: Session):
    # The departure from the plan's B3, as a row: UX-3's copy is FOUR sentences,
    # and a required reason needs a fifth that -2896 has no copy for.
    planted = _bridge_initiative(db_session, "init-arch-op-noreason")
    changed = set_archetype(db_session, planted.initiative, archetype="village", actor="operator")
    assert changed.chosen is StructureArchetype.VILLAGE
    assert _events(db_session, planted.initiative)[0].get("reason") in (
        "",
        None,
    )


def test_the_event_is_recorded_in_the_callers_transaction(db_session: Session):
    # `EventBus.add` rather than `publish`: the event and the columns are one
    # write, so a refusal later in the same flush cannot leave an event claiming
    # a transition that did not land. `conceptual_transitions._record` records
    # that reasoning and this is the same shape, so the spelling is asserted
    # over the source — the behavioural difference only shows on a flush that
    # fails, which no test can provoke without reaching into the ORM.
    planted = _bridge_initiative(db_session, "init-arch-op-atomic")
    set_archetype(db_session, planted.initiative, archetype="village", actor="operator")
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is StructureArchetype.VILLAGE
    assert len(_events(db_session, planted.initiative)) == 1
    source = CHOICE_MODULE.read_text()
    assert "EventBus().add" in source
    assert "EventBus().publish" not in source


# --------------------------------------------------------------------------- #
# UX-2 — the three patch surfaces refuse it
# --------------------------------------------------------------------------- #


def test_update_ticket_refuses_the_archetype(db_session: Session):
    planted = _bridge_initiative(db_session, "init-arch-patch-update")
    with pytest.raises(ValueError, match="loregarden_set_initiative_archetype"):
        execute_tool(
            db_session,
            McpTool.UPDATE_TICKET.value,
            {"ticket_id": planted.initiative.external_id, "archetype": "village"},
        )
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is StructureArchetype.BRIDGE
    assert _events(db_session, planted.initiative) == []


def test_create_ticket_refuses_the_archetype_too(db_session: Session):
    # UNCONDITIONAL, unlike `is_conceptual`'s refusal, which is skipped while
    # creating: `archetype` is not a create-time value, because a new initiative
    # has no pieces and UX-4 defers the write until the first one.
    with pytest.raises(ValueError, match="loregarden_set_initiative_archetype"):
        execute_tool(
            db_session,
            McpTool.CREATE_TICKET.value,
            {
                "workspace_slug": "loregarden",
                "title": "A new initiative",
                "work_item_type": "initiative",
                "archetype": "tower",
            },
        )


def test_rest_patch_cannot_name_the_archetype(client, db_session: Session):
    planted = _bridge_initiative(db_session, "init-arch-patch-rest")
    refused = client.patch(f"/api/tickets/{planted.initiative.id}", json={"archetype": "village"})
    # 422 and not 400: this is the patch MODEL refusing an unknown field, which
    # is `extra="forbid"` doing its job. The 400-carrying-a-sentence path is the
    # operation's, below.
    assert refused.status_code == 422, refused.text
    assert "archetype" in refused.text
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is StructureArchetype.BRIDGE


# --------------------------------------------------------------------------- #
# UX-3 — the four sentences, each in isolation
# --------------------------------------------------------------------------- #


def test_c_refuses_an_unknown_archetype_name(db_session: Session):
    planted = _bridge_initiative(db_session, "init-arch-refuse-c")
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, planted.initiative, archetype="Castle", actor="operator")
    assert str(refused.value) == UNKNOWN_NAME.format(name="Castle")


def test_c_answers_400_and_never_a_pydantic_422(db_session: Session):
    # The reason the argument is typed `str`. A 422 would carry pydantic's own
    # wording, and -2896 shows this sentence verbatim.
    planted = _bridge_initiative(db_session, "init-arch-refuse-c-400")
    with pytest.raises(ValueError) as refused:
        run_operation(
            db_session,
            OperationId.INITIATIVE_ARCHETYPE_SET,
            {"ticket_id": planted.initiative.external_id, "archetype": "Castle"},
            Caller(transport=Transport.REST),
        )
    assert str(refused.value) == UNKNOWN_NAME.format(name="Castle")


def test_b_refuses_a_ticket_that_is_not_an_initiative(db_session: Session):
    piece = make_workspace_ticket(
        db_session, "lg-construction-view-2895", state=TicketState.IN_PROGRESS
    )
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, piece, archetype="tower", actor="operator")
    assert str(refused.value) == NOT_AN_INITIATIVE.format(external_id="lg-construction-view-2895")


def test_d_refuses_an_initiative_with_no_pieces(db_session: Session):
    planted = plant(db_session, external_id="init-pre-tinkercg-3", assemblies={})
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, planted.initiative, archetype="bridge", actor="operator")
    assert str(refused.value) == NOTHING_TO_SHAPE.format(external_id="init-pre-tinkercg-3")


def test_a_refuses_the_archetype_already_stored(db_session: Session):
    planted = _bridge_initiative(db_session, "init-tinkercg-build-1")
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, planted.initiative, archetype="bridge", actor="operator")
    assert str(refused.value) == SAME_ARCHETYPE.format(
        external_id="init-tinkercg-build-1", chosen="Bridge"
    )


def test_every_refusal_leaves_the_column_and_the_history_untouched(db_session: Session):
    # "Raised as `ValueError` BEFORE anything is assigned": a half-applied
    # refusal would leave a bumped revision, or an event claiming a move that
    # did not happen. Asserted for all four conditions in one row, because the
    # claim is about the WRITE and not about the wording.
    planted = _bridge_initiative(db_session, "init-arch-refuse-clean")
    piece = make_workspace_ticket(db_session, "lg-arch-not-an-initiative")
    empty = plant(db_session, external_id="init-arch-refuse-clean-empty", assemblies={})
    revision = planted.initiative.revision
    attempts = [
        (planted.initiative, "Castle"),
        (piece, "tower"),
        (empty.initiative, "tower"),
        (planted.initiative, "bridge"),
    ]
    for ticket, name in attempts:
        with pytest.raises(ValueError):
            set_archetype(db_session, ticket, archetype=name, actor="operator")
    db_session.refresh(planted.initiative)
    db_session.refresh(empty.initiative)
    assert planted.initiative.archetype is StructureArchetype.BRIDGE
    assert planted.initiative.revision == revision
    assert empty.initiative.archetype is None
    assert _events(db_session, planted.initiative) == []
    assert _events(db_session, empty.initiative) == []
    assert _events(db_session, piece) == []


# --------------------------------------------------------------------------- #
# UX-3 — the order, where two conditions are tripped at once
# --------------------------------------------------------------------------- #


def test_c_wins_over_b_when_a_piece_is_named_with_an_unknown_archetype(
    db_session: Session,
):
    # The order is (c), (b), (d), (a). Both conditions hold here, and the
    # EARLIER one answers — which is how an operator with a typo is told about
    # the typo rather than about the ticket they named.
    piece = make_workspace_ticket(db_session, "lg-arch-order-cb")
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, piece, archetype="Castle", actor="operator")
    assert str(refused.value) == UNKNOWN_NAME.format(name="Castle")


def test_c_wins_over_d_when_an_empty_initiative_is_named_with_an_unknown_name(
    db_session: Session,
):
    empty = plant(db_session, external_id="init-arch-order-cd", assemblies={})
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, empty.initiative, archetype="Castle", actor="operator")
    assert str(refused.value) == UNKNOWN_NAME.format(name="Castle")


def test_b_wins_over_d_for_a_piece_with_no_subtree(db_session: Session):
    # A leaf ticket is both "not an initiative" and "has no pieces in its
    # subtree". (b) is earlier, and it is the one that tells the operator
    # something they can act on: the other is advice about an initiative.
    piece = make_workspace_ticket(db_session, "lg-arch-order-bd")
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, piece, archetype="tower", actor="operator")
    assert str(refused.value) == NOT_AN_INITIATIVE.format(external_id="lg-arch-order-bd")


def test_d_wins_over_a_for_an_empty_initiative_holding_a_stored_archetype(
    db_session: Session,
):
    # The one ordering a reader is most likely to get backwards, and the reason
    # the order is fixed rather than emergent: an initiative whose pieces were
    # all moved away still carries the archetype it was given, so BOTH (d) and
    # (a) hold. (d) is earlier, because "there is no structure to re-shape" is
    # the fact that makes the request meaningless.
    planted = plant(db_session, external_id="init-arch-order-da", assemblies={"A": ["a1"]})
    choose_archetype(db_session, planted.initiative)
    db_session.refresh(planted.initiative)
    stored = planted.initiative.archetype
    assert stored is not None
    # Move the only pieces out of the subtree, so the initiative is empty again
    # while the stored archetype remains.
    for ticket in (planted.leaves["a1"], planted.assemblies["A"]):
        ticket.parent_ticket_id = None
        db_session.add(ticket)
    db_session.commit()
    with pytest.raises(ValueError) as refused:
        set_archetype(db_session, planted.initiative, archetype=stored.value, actor="operator")
    assert str(refused.value) == NOTHING_TO_SHAPE.format(external_id="init-arch-order-da")


def test_the_four_sentences_are_one_sentence_each(db_session: Session):
    # UX-3's shape, as a check on the copy rather than on the code: one
    # sentence, naming the condition that failed AND what to do next. A
    # two-sentence refusal is one -2896 cannot show inline, which is the reason
    # the shape is fixed at all.
    for template in (SAME_ARCHETYPE, NOT_AN_INITIATIVE, UNKNOWN_NAME, NOTHING_TO_SHAPE):
        rendered = template.format(external_id="init-x", chosen="Bridge", name="Castle")
        assert rendered.count(".") == 0, rendered
        assert ";" in rendered, rendered
        assert rendered[0] != " " and not rendered.endswith(" ")
