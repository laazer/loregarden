"""Filing a friction record: reachability, the two vocabularies, the ladder, actionability.

Ticket `lg-carry-product-828` · spec `b2c65b12` F1, F2, F3, F4, F6
(acceptance criteria 1, 3, 4, 5). The loop key and the merge are pinned next
door in `test_friction_loop.py`, the roll-up in `test_friction_rollup.py`, and
the per-loop evidence read in `test_friction_evidence_api.py`.

What this suite holds, in one line each:

- a tool defined and unreachable is the silent half-failure, so all FOUR
  `tool_ids` list memberships are named in one test (F1.1);
- filing creates no ticket (F1.2);
- the roles are a closed set of seven that names its own escape, and the escape
  is a SUCCESSFUL write rather than a refusal (F2);
- the exits are a ladder whose declaration order IS the ranking, each role's
  allowed set is data, and a later exit owes a reason (F3);
- a record missing its outside judge or its improvement metric is REPORTED, not
  refused — the one inversion that loses the signal the ticket exists to
  collect (F4);
- the refusal list R1-R8 and the matching not-refused list (F6).
"""

from __future__ import annotations

import json
from types import MappingProxyType
from typing import Any

import pytest
from loregarden.mcp.operation_tools import OPERATION_TOOLS
from loregarden.mcp.tool_ids import (
    CONTROL_PLANE_WRITE_MCP_TOOLS,
    STAGE_DEFAULT_MCP_TOOLS,
    TICKET_SCOPED_MCP_TOOLS,
    McpTool,
)
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Ticket
from loregarden.models.domain.friction_enums import ALLOWED_EXITS, FrictionExit, FrictionRole
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.models.domain.intervention_enums import InterventionCause
from loregarden.services.fix_coverage import MIN_ANSWER, MIN_WAIVER
from loregarden.services.friction.schemas import parse_friction
from loregarden.services.operations.call import OPERATIONS
from loregarden.services.operations.spec import Effect, OperationId, Transport
from sqlmodel import Session, func, select
from tests.friction_helpers import (  # noqa: F401 - fixtures by name
    FRICTION_RECORD,
    RECORD_TOOL,
    initiative_fixture,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    record_values,
    ticket_fixture,
    workspace_fixture,
)


def file_friction(session: Session, ticket: Ticket, **overrides: Any) -> dict[str, Any]:
    """File through the surface an agent actually calls, and return the result."""
    # The ticket is a DEFAULT an override replaces, not a second value for one
    # argument: `file_friction(..., ticket_id="lg-no-such-ticket-9999")` is how
    # R8 is exercised, and passing both raised TypeError before anything was
    # filed — which `pytest.raises(ValueError)` then reported as the refusal
    # never happening (implement, run_773202).
    arguments = record_values(**{"ticket_id": ticket.external_id, **overrides})
    return json.loads(execute_tool(session, RECORD_TOOL, arguments))


def refusal(values: dict[str, Any]) -> str:
    """The message a shape refusal carries. Pure: no session, no resolution (F6)."""
    with pytest.raises(ValueError) as excinfo:
        parse_friction(values)
    return str(excinfo.value)


def loops(session: Session) -> list[FrictionLoop]:
    return list(session.exec(select(FrictionLoop)).all())


def evidence(session: Session) -> list[FrictionEvidence]:
    return list(session.exec(select(FrictionEvidence)).all())


# =========================================================================== #
# F1 — an orchestrated agent can file one during any run (AC1)
# =========================================================================== #


def test_the_tool_is_in_all_four_lists_that_make_it_reachable():
    """F1.1. Reachability is FOUR memberships, and missing one goes red nowhere else.

    The tool would exist, be advertised by its module, pass every other test in
    this file, and no run could call it. Each assertion carries the consequence
    of its own absence so the next hand knows why the list is named here.
    """
    assert McpTool.RECORD_FRICTION == "loregarden_record_friction"
    assert McpTool.RECORD_FRICTION in STAGE_DEFAULT_MCP_TOOLS, (
        "no stage run is offered the tool, which is what 'during any run' means"
    )
    assert McpTool.RECORD_FRICTION in CONTROL_PLANE_WRITE_MCP_TOOLS, (
        "every filing waits on a human click, and an unattended run spends its timeout on it"
    )
    assert McpTool.RECORD_FRICTION in TICKET_SCOPED_MCP_TOOLS, (
        "a chat turn on a ticket does not fill ticket_id, so the filing names no ticket"
    )


def test_the_tool_name_maps_to_the_one_operation_that_handles_it():
    """F1.1's other half: the member can be in all four lists and dispatch nowhere."""
    assert OPERATION_TOOLS[McpTool.RECORD_FRICTION.value] == OperationId.FRICTION_RECORD


def test_the_operation_is_a_write_and_states_why_rest_cannot_reach_it():
    """F1.3. A transport turned off with no reason is turned off by accident."""
    operation = OPERATIONS[OperationId.FRICTION_RECORD]

    assert operation.effect is Effect.WRITE
    assert Transport.REST in operation.unavailable_on
    assert len(operation.unavailable_on[Transport.REST].strip()) >= MIN_WAIVER


def test_filing_writes_one_loop_one_evidence_row_and_creates_no_ticket(db_session, ticket):
    """F1.2 / AC1. "Without creating a ticket" is the criterion, so count the tickets.

    An implementation that files a ticket-shaped record would satisfy every
    other assertion in this suite; only the count catches it.
    """
    before = db_session.exec(select(func.count()).select_from(Ticket)).one()

    result = file_friction(db_session, ticket)

    assert result["actionable"] is True
    assert len(loops(db_session)) == 1
    assert len(evidence(db_session)) == 1
    assert db_session.exec(select(func.count()).select_from(Ticket)).one() == before


def test_the_two_tables_are_the_storage_and_carry_their_settled_names(db_session, ticket):
    """AC1 names the two tables; a reader, a migration and the roll-up all match on them."""
    assert FrictionLoop.__tablename__ == "friction_loops"
    assert FrictionEvidence.__tablename__ == "friction_evidence"


def test_a_filing_is_not_an_artifact_row(db_session, ticket):
    """Out of scope, asserted: storage is two tables, so no ArtifactKind is owed.

    The cheapest wrong implementation of this ticket is the one the plan's
    "smallest case" rejected — an `artifacts` row keyed by ticket. It passes
    `actionable`, it passes the refusals, and it makes AC6's identity
    impossible. Counting the ticket's artifacts is what sees it.
    """
    from loregarden.models.domain import Artifact

    before = db_session.exec(select(func.count()).select_from(Artifact)).one()
    file_friction(db_session, ticket)

    assert db_session.exec(select(func.count()).select_from(Artifact)).one() == before


# =========================================================================== #
# F2 — the role vocabulary is closed, and names its own escape (AC3)
# =========================================================================== #


def test_the_roles_are_exactly_seven_in_the_criterion_s_own_order():
    """F2.1. Order is part of the criterion: AC3 lists them, and `unclassified` is last."""
    assert [member.value for member in FrictionRole] == [
        "retry",
        "judge",
        "approve",
        "carry_context",
        "trigger_by_hand",
        "stand_in",
        "unclassified",
    ]


def test_unclassified_mirrors_the_intervention_ledger_s_own_escape():
    """F2.1. AC3 says "mirroring InterventionCause.UNCLASSIFIED" — so the precedent exists.

    Not a style point: the mirrored thing is that an unmappable instance is
    RECORDED and listed so the set can be revised, which is the next two tests.
    """
    assert InterventionCause.UNCLASSIFIED == "unclassified"
    assert FrictionRole.UNCLASSIFIED.value == InterventionCause.UNCLASSIFIED.value


def test_no_friction_role_was_added_to_the_intervention_causes():
    """Out of scope, asserted. The two ledgers are different axes and stay separate.

    `InterventionCause` is why-the-plane-paused (GATE, LANDING, HARNESS),
    computed from approvals and blocks; friction is an agent's observation on a
    person-role axis. A role leaking across is the merge the spec refused.
    """
    causes = {member.value for member in InterventionCause}
    roles = {member.value for member in FrictionRole} - {"unclassified"}

    assert causes & roles == set()


def test_a_role_outside_the_enum_is_refused_naming_the_accepted_values():
    """F2.2 / R1. "Refused" is only half the criterion; the message is the other half.

    An implementation that raises a bare `ValidationError` leaves the agent
    guessing at a closed vocabulary it cannot see, which is how the next filing
    becomes `unclassified` for the wrong reason.
    """
    message = refusal(record_values(role="context_switch"))

    assert "role" in message
    for member in FrictionRole:
        assert member.value in message, f"the refusal does not name {member.value}"


def test_an_instance_that_fits_no_role_is_a_successful_write(db_session, ticket):
    """F2.3 / AC3. `unclassified` is a WRITE, never an error — it is the signal.

    Refusing it is the same loss as dropping the member, wearing a validation
    hat: the only record of "the set is wrong" is the one the set refuses.
    """
    result = file_friction(
        db_session,
        ticket,
        role="unclassified",
        proposed_exit="advise_person",
        loop="nothing in the six roles describes what the operator did here",
    )

    assert result["actionable"] is True
    stored = loops(db_session)
    assert [loop.role for loop in stored] == [FrictionRole.UNCLASSIFIED]


# =========================================================================== #
# F3 — exits are a cheapest-first ladder, and a later exit owes a reason (AC4)
# =========================================================================== #


def test_the_exits_are_exactly_seven_and_their_declaration_order_is_the_ranking():
    """F3.1 / AC4. No `rank` column: a second answer to one order is the defect.

    If a `rank` field ever appears, two readers disagree about "cheapest" and
    the chip on the row is right only by coincidence.
    """
    assert [member.value for member in FrictionExit] == [
        "delete_stale_rule",
        "change_nearest_artifact",
        "mechanical_check",
        "new_skill",
        "automatic_trigger",
        "global_rule",
        "advise_person",
    ]
    assert not hasattr(FrictionExit, "rank")


def test_allowed_exits_covers_every_role_is_non_empty_and_is_in_ladder_order():
    """F3.2 / AC4. The three properties a reader of the chip depends on.

    `later_exits` (F7.7) is a slice of these tuples, so a tuple out of ladder
    order renders a "cheapest exit" that is not the cheapest, and the single
    signature move of the whole surface says something false.
    """
    ladder = list(FrictionExit)

    assert set(ALLOWED_EXITS) == set(FrictionRole), "a role with no ladder cannot be filed"
    for role in FrictionRole:
        allowed = ALLOWED_EXITS[role]
        assert allowed, f"{role.value} has an empty ladder, so no exit could ever close it"
        assert len(set(allowed)) == len(allowed), f"{role.value} names an exit twice"
        positions = [ladder.index(member) for member in allowed]
        assert positions == sorted(positions), f"{role.value}'s ladder is not cheapest-first"


def test_allowed_exits_cannot_be_mutated_by_an_importer():
    """F3.2. A plain dict lets any importer rewrite the ladder for the whole process.

    `MappingProxyType` is the shape `artifact_kind_owners` already uses; a dict
    would pass every other assertion here.
    """
    assert isinstance(ALLOWED_EXITS, MappingProxyType)
    with pytest.raises(TypeError):
        ALLOWED_EXITS[FrictionRole.RETRY] = ()  # type: ignore[index]


def test_unclassified_allows_every_exit_in_ladder_order():
    """F3.2. A role that exists to say "no role fits" has no settled ladder to narrow."""
    assert ALLOWED_EXITS[FrictionRole.UNCLASSIFIED] == tuple(FrictionExit)


def test_an_exit_outside_the_role_s_allowed_set_is_refused_naming_that_set():
    """F3.3 / R2. `retry` cannot be closed by a new skill, and the refusal says what can."""
    message = refusal(record_values(role="retry", proposed_exit="new_skill"))

    assert "proposed_exit" in message
    for member in ALLOWED_EXITS[FrictionRole.RETRY]:
        assert member.value in message


def test_a_later_exit_with_no_reason_is_refused_and_the_cheapest_one_owes_none(db_session, ticket):
    """F3.4 / F3.5 / R3. The pair, because either half alone passes a wrong build.

    Refusing everything that is not `allowed[0]` passes the first assertion;
    refusing nothing passes the last. Only both together pin the rule.
    """
    allowed = ALLOWED_EXITS[FrictionRole.RETRY]
    later = allowed[1].value

    message = refusal(record_values(role="retry", proposed_exit=later, why_not_earlier=None))
    assert "why_not_earlier" in message
    assert str(MIN_WAIVER) in message

    # Present, but not an answer: the floor is what separates a reason from a shrug.
    short = refusal(record_values(role="retry", proposed_exit=later, why_not_earlier="too slow"))
    assert "why_not_earlier" in short

    result = file_friction(
        db_session,
        ticket,
        proposed_exit=later,
        why_not_earlier="the mechanical check cannot see the failure until the gate has run",
    )
    assert result["actionable"] is True
    [loop] = loops(db_session)
    assert loop.proposed_exit == allowed[1]
    assert loop.why_not_earlier.startswith("the mechanical check cannot see")


def test_the_cheapest_allowed_exit_needs_no_reason(db_session, ticket):
    """F3.5. `allowed[0]` owes nothing; the base payload is exactly that case."""
    assert FRICTION_RECORD["proposed_exit"] == ALLOWED_EXITS[FrictionRole.RETRY][0].value

    result = file_friction(db_session, ticket, why_not_earlier=None)

    assert result["actionable"] is True
    assert loops(db_session)[0].why_not_earlier == ""


def test_a_placeholder_reason_is_not_a_reason():
    """F3.4's mutant: `len(value) >= MIN_WAIVER` alone accepts `<why not earlier>`.

    `fix_coverage._answered` already refuses a value that opens with `<`, which
    is the shape a prompt's own template leaves behind. A length-only check
    passes it and the waiver means nothing.
    """
    message = refusal(
        record_values(
            role="retry",
            proposed_exit=ALLOWED_EXITS[FrictionRole.RETRY][1].value,
            why_not_earlier="<why the cheaper exit could not have held this loop>",
        )
    )

    assert "why_not_earlier" in message


def test_unclassified_owes_no_reason_for_any_exit(db_session, ticket):
    """F3.6 / AC4. The exemption, stated: no settled ladder, so no debt against one.

    This is the assertion that fails if the later-exit rule is implemented as
    "position in `FrictionExit`" rather than "position in `ALLOWED_EXITS[role]`":
    `advise_person` is last in both, and for `unclassified` it is still free.
    """
    result = file_friction(
        db_session,
        ticket,
        role="unclassified",
        proposed_exit="advise_person",
        why_not_earlier=None,
    )

    assert result["actionable"] is True
    assert loops(db_session)[0].why_not_earlier == ""


# =========================================================================== #
# F4 — actionability is reported, never refused (AC5)
# =========================================================================== #


def test_a_record_with_neither_answer_is_stored_and_reported(db_session, ticket):
    """F4.1 / AC5. "Must not raise" is the criterion's own word. Nothing raises.

    The whole risk of this requirement is a `ValidationError`. If anyone
    implements it that way this test is the one that goes red, which is why it
    asserts the stored row as well as the result.
    """
    result = file_friction(db_session, ticket, outside_judge=None, improvement_metric=None)

    assert result["actionable"] is False
    assert sorted(result["missing"]) == ["improvement_metric", "outside_judge"]
    [loop] = loops(db_session)
    assert loop.actionable is False
    assert loop.outside_judge == ""
    assert loop.improvement_metric == ""
    assert len(evidence(db_session)) == 1, "the evidence is stored exactly as filed"


def test_only_the_missing_one_is_named(db_session, ticket):
    """F4.2. `missing` is which of the two, not a boolean wearing a list's clothes.

    An implementation that returns both names whenever either is absent passes
    F4.1 and tells the operator to repair a field that is already answered.
    """
    result = file_friction(db_session, ticket, improvement_metric=None)

    assert result["actionable"] is False
    assert result["missing"] == ["improvement_metric"]


def test_both_answered_is_actionable_with_nothing_missing(db_session, ticket):
    """F4.3. The positive case, so `actionable: false` cannot be hardcoded."""
    result = file_friction(db_session, ticket)

    assert result["actionable"] is True
    assert result["missing"] == []


def test_a_short_answer_counts_as_missing_rather_than_as_naming_one(db_session, ticket):
    """F4.5. "tbd" is under MIN_ANSWER, so it names no metric — and is still STORED.

    Two mutants die here: a presence-only check (`if value:`), which calls
    "tbd" an answer; and a refusal, which loses the record. The stored value is
    asserted to be the filed one, because AC5 says "stores the record exactly as
    filed".
    """
    assert len("tbd") < MIN_ANSWER

    result = file_friction(db_session, ticket, improvement_metric="tbd")

    assert result["actionable"] is False
    assert result["missing"] == ["improvement_metric"]
    assert loops(db_session)[0].improvement_metric == "tbd"


def test_a_placeholder_answer_is_not_an_answer(db_session, ticket):
    """F4.5's sibling mutant: long enough, and still the prompt's own template.

    `<which number would show this got better>` clears MIN_ANSWER on length
    alone. The same `_answered` floor the waiver uses refuses it.
    """
    result = file_friction(
        db_session, ticket, improvement_metric="<which number would show this got better>"
    )

    assert result["actionable"] is False
    assert result["missing"] == ["improvement_metric"]


def test_neither_field_is_measured_and_no_series_is_stored(db_session, ticket):
    """AC5 / out of scope. Both fields are NAMED, never measured.

    A `value`, `measured_at` or `series` column on the loop is the capability
    the spec put out of scope; this fails the moment one appears.
    """
    file_friction(db_session, ticket)

    columns = set(FrictionLoop.model_fields)
    assert not columns & {"metric_value", "measured_at", "series", "improvement_series"}


# =========================================================================== #
# F6 — the refusal list, and the matching not-refused list
# =========================================================================== #


def test_what_was_manual_must_be_an_answer():
    """R4. The field is the record's content; a one-word one records nothing."""
    message = refusal(record_values(what_was_manual="ran it"))

    assert "what_was_manual" in message
    assert str(MIN_ANSWER) in message


def test_a_loop_name_under_the_floor_is_refused():
    """R5. Measured AFTER normalization, so whitespace cannot pad it over the floor."""
    message = refusal(record_values(loop="   a   b   "))

    assert "loop" in message


def test_a_newline_in_a_single_line_field_is_refused():
    """R6. The roll-up renders one line per field; a second line is a row that lies."""
    message = refusal(record_values(what_was_manual="re-ran the gate by hand\nthen again"))

    assert "what_was_manual" in message


def test_an_unknown_field_is_refused_rather_than_dropped():
    """R6. `extra="forbid"`: a misspelled argument that is silently dropped is a
    record missing the field the agent believed it filed."""
    message = refusal(record_values(propsed_exit="mechanical_check"))

    assert "propsed_exit" in message


def test_an_owner_workspace_that_names_no_workspace_is_refused(db_session, ticket):
    """R7. Resolution, not shape: the roll-up groups by this slug, and a group
    headed by a workspace that does not exist is a group nobody owns."""
    with pytest.raises(ValueError) as excinfo:
        file_friction(db_session, ticket, proposed_owner_workspace="not-a-workspace")

    assert "not-a-workspace" in str(excinfo.value)
    assert "proposed_owner_workspace" in str(excinfo.value)


def test_a_ticket_id_that_does_not_resolve_is_refused(db_session, ticket):
    """R8. The filing names the ticket the run is on; it never creates one."""
    with pytest.raises(ValueError) as excinfo:
        file_friction(db_session, ticket, ticket_id="lg-no-such-ticket-9999")

    assert "lg-no-such-ticket-9999" in str(excinfo.value)


def test_a_real_workspace_outside_the_initiative_is_not_refused(
    db_session, ticket, other_workspace
):
    """F6.2 / F7.4. The fourth not-refused case: owner is a real workspace, and
    the initiative does not reach it. Refusing it would make the roll-up unable
    to say "the fix belongs to a workspace this initiative does not cover"."""
    result = file_friction(db_session, ticket, proposed_owner_workspace=other_workspace.slug)

    assert result["actionable"] is True
    assert loops(db_session)[0].proposed_owner_workspace == other_workspace.slug


def test_the_floors_are_imported_from_fix_coverage_and_not_redefined():
    """F6.3 / F5.6 / AC4. Two records, one floor: a local copy drifts silently.

    Read as source text rather than as a value, because a module that assigns
    `MIN_WAIVER = 20` passes an equality check today and diverges the day
    `fix_coverage` moves its own.
    """
    from pathlib import Path

    import loregarden

    package = Path(loregarden.__file__).resolve().parent
    for source in sorted((package / "services" / "friction").rglob("*.py")):
        text = source.read_text(encoding="utf-8")
        for name in ("MIN_ANSWER", "MIN_WAIVER"):
            assert f"{name} =" not in text and f"{name}=" not in text, (
                f"{source.name} defines its own {name}; import it instead"
            )
        assert "def claim_slug" not in text, (
            f"{source.name} copies claim_slug; import it from "
            "services.asserted_not_proven.record so the key cannot fork"
        )
