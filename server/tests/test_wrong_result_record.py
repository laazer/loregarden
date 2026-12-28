"""Filing a wrong result: reachability, the vocabulary, the three answers, the identity.

Ticket `lg-carry-product-896` · spec `9ccf9540` R1, R2, R3, R4 (acceptance
criteria 1 and 2). The prohibition that a filing moves nothing is next door in
`test_wrong_result_not_a_transition.py` (R5); the initiative's roll-up and the
paired outcome reading are in `test_outcome_rollup.py` (R6, R7).

What this suite holds, in one line each:

- a tool defined and unreachable is the silent half-failure, so all four
  `tool_ids` memberships are named in one test (R4.1);
- the record is its own table beside friction's, and counting one never reads
  the other's rows (R1.3) — the instrument exists precisely because the
  friction count could not see a wrong result;
- `DiscoveredBy` is six members with `unclassified` LAST, and whether a check
  could have caught the defect is a separate boolean rather than a seventh
  member (R1.2);
- a filing names what completed the work in `CriterionSettlement.settled_by`'s
  own spelling, the criterion the ticket really has, and how the defect was
  found (R2);
- **a BLANK criterion is accepted** — the one inversion this module must not
  make, because a defect no criterion covered is the exact case the instrument
  was written for (R2.3);
- identity is the normalized statement scoped to its ticket, and a second
  filing fills blanks without overwriting anything (R3).

Two assertions here exist to kill a mutation nothing else catches, and both say
so on the line: `completed_by="operator"` is eight characters and must be
ACCEPTED (a MIN_ANSWER floor copied onto that field refuses a value AC2 pins as
legal), and a criterion the ticket HAS but never settled must be accepted with a
null settlement link (an implementation that validates against the settlements
table instead of the ticket's own criteria refuses a real criterion).
"""

from __future__ import annotations

import ast
import json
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
from loregarden.models.domain import CriterionSettlement, Ticket
from loregarden.models.domain.friction_enums import ALLOWED_EXITS, FrictionExit, FrictionRole
from loregarden.models.domain.friction_tables import FrictionLoop
from loregarden.models.domain.intervention_enums import InterventionCause
from loregarden.models.domain.wrong_result_enums import DiscoveredBy
from loregarden.models.domain.wrong_result_tables import WrongResult
from loregarden.services.fix_coverage import MIN_ANSWER
from loregarden.services.operations.call import OPERATIONS
from loregarden.services.operations.spec import Effect, OperationId, Transport
from loregarden.services.wrong_result.schemas import parse_wrong_result
from sqlmodel import Session, func, select
from tests.source_ast import PACKAGE, parse_source
from tests.wrong_result_helpers import (  # noqa: F401 - fixtures by name
    RECORD_TOOL,
    THE_CRITERION,
    THE_RUN,
    WRONG_RESULT,
    completed_leaf,
    initiative_fixture,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    record_values,
    settle,
    ticket_fixture,
    workspace_fixture,
)

PACKAGE_DIR = PACKAGE / "services" / "wrong_result"


def file_wrong_result(session: Session, ticket: Ticket, **overrides: Any) -> dict[str, Any]:
    """File through the surface an agent actually calls, and return the result.

    The ticket is a DEFAULT an override replaces, not a second value for one
    argument, so `file_wrong_result(..., ticket_id="lg-no-such-ticket-9999")`
    exercises the unknown-ticket refusal rather than raising `TypeError` before
    anything is filed — which `pytest.raises` would then report as the refusal
    never happening.
    """
    arguments = record_values(**{"ticket_id": ticket.external_id, **overrides})
    return json.loads(execute_tool(session, RECORD_TOOL, arguments))


def refusal(values: dict[str, Any]) -> str:
    """The message a shape refusal carries. Pure: no session, no resolution."""
    with pytest.raises(ValueError) as excinfo:
        parse_wrong_result(values)
    return str(excinfo.value)


def results(session: Session) -> list[WrongResult]:
    return list(session.exec(select(WrongResult)).all())


# =========================================================================== #
# R4 — the tool exists, is reachable, and writes (AC1)
# =========================================================================== #


def test_the_tool_is_in_all_four_lists_that_make_it_reachable():
    """R4.1. Reachability is FOUR memberships, and missing one goes red nowhere else.

    The tool would exist, be advertised by its module, pass every other test in
    this file, and no run could call it. Each assertion carries the consequence
    of its own absence.
    """
    assert McpTool.RECORD_WRONG_RESULT == "loregarden_record_wrong_result"
    assert McpTool.RECORD_WRONG_RESULT in STAGE_DEFAULT_MCP_TOOLS, (
        "no stage run is offered the tool, which is what 'an agent records one during any run' means"
    )
    assert McpTool.RECORD_WRONG_RESULT in CONTROL_PLANE_WRITE_MCP_TOOLS, (
        "every filing waits on a human click, and an unattended run spends its timeout on it"
    )
    assert McpTool.RECORD_WRONG_RESULT in TICKET_SCOPED_MCP_TOOLS, (
        "a chat turn on a ticket does not fill ticket_id, so the filing names no ticket"
    )


def test_the_tool_name_maps_to_the_one_operation_that_handles_it():
    """R4.1's other half: the member can be in all four lists and dispatch nowhere."""
    assert OPERATION_TOOLS[McpTool.RECORD_WRONG_RESULT.value] == OperationId.WRONG_RESULT_RECORD


def test_the_operation_is_a_write_and_states_why_rest_cannot_reach_it():
    """R4.3. A transport turned off with no reason is turned off by accident.

    The reason is asserted NON-EMPTY as well as present: `unavailable_on` with
    an empty string is an omission wearing the shape of a decision.
    """
    operation = OPERATIONS[OperationId.WRONG_RESULT_RECORD]

    assert operation.effect is Effect.WRITE
    assert Transport.REST in operation.unavailable_on
    assert operation.unavailable_on[Transport.REST].strip(), (
        "REST is refused with no stated reason, which reads as an oversight"
    )


def test_the_call_model_is_the_record_plus_exactly_the_ticket_and_the_run():
    """R4.2. A field added to the record and missed by the tool is unfilable.

    Asserted by COMPARISON rather than by listing the tool's fields, so a new
    record field fails here until the tool carries it — the `asserted_claims.py`
    counter-example is what this shape exists to avoid.
    """
    from loregarden.services.operations.wrong_result_operations import Call
    from loregarden.services.wrong_result.schemas import WrongResultRecord

    assert set(Call.model_fields) - set(WrongResultRecord.model_fields) == {"ticket_id", "run_id"}
    assert not set(WrongResultRecord.model_fields) - set(Call.model_fields)


def test_every_field_the_agent_fills_has_a_non_empty_description():
    """R2.7. `use_attribute_docstrings` reads the SOURCE literal.

    A description built by interpolating a constant is silently EMPTY, which is
    strictly worse than a stale sentence: the agent reading the tool schema is
    told the field exists and nothing about what goes in it. Asserted non-empty,
    never only equal to something, because empty-equals-empty passes.
    """
    from loregarden.services.operations.wrong_result_operations import Call

    blank = [
        name for name, field in Call.model_fields.items() if not (field.description or "").strip()
    ]

    assert blank == [], f"fields advertised to the agent with no description: {blank}"


def test_filing_round_trips_through_the_tool(db_session, ticket):
    """R1.1 / R4.1. One row, naming the ticket, readable back through the ORM."""
    answer = file_wrong_result(db_session, ticket)

    (row,) = results(db_session)
    assert row.ticket_id == ticket.id
    assert row.what_was_wrong == WRONG_RESULT["what_was_wrong"]
    assert row.discovered_by is DiscoveredBy.LATER_TEST
    assert row.could_a_check_have_caught_it is True
    assert answer["result_key"] == row.result_key


# =========================================================================== #
# R1 — its own table, its own vocabulary, and never friction's (AC1)
# =========================================================================== #


def test_discovered_by_is_exactly_six_members_with_unclassified_last():
    """R1.2. Declaration order is asserted the way friction's ladder is.

    `unclassified` LAST is not cosmetic: it is the escape hatch, and a
    vocabulary whose escape sits in the middle reads as one answer among equals.
    """
    assert tuple(member.value for member in DiscoveredBy) == (
        "later_ticket",
        "person_used_it",
        "later_test",
        "review_of_other_work",
        "production",
        "unclassified",
    )


def test_whether_a_check_could_have_caught_it_is_not_a_discovery_route():
    """R1.2 / AC2. The same route can be either answer, so it is its own boolean.

    Encoding it in the vocabulary would make `discovered_by` answer two
    questions at once, and the day one answer changes the other moves with it.
    """
    assert not [m for m in DiscoveredBy if "check" in m.value or "caught" in m.value]

    accepted = parse_wrong_result(
        record_values(discovered_by="later_test", could_a_check_have_caught_it=False)
    )
    assert accepted.discovered_by is DiscoveredBy.LATER_TEST
    assert accepted.could_a_check_have_caught_it is False


def test_counting_wrong_results_and_counting_friction_loops_are_two_queries(db_session, ticket):
    """R1.3. The two records stay queryable apart: that is the whole criterion.

    One of each is filed against the SAME ticket, because a build that routed
    wrong results into `friction_loops` would still produce one row per filing
    and pass a test that only counted its own table.
    """
    file_wrong_result(db_session, ticket)
    db_session.add(
        FrictionLoop(
            loop_key="a-loop-key",
            loop="the operator starts the follow-up stage by hand",
            role=FrictionRole.TRIGGER_BY_HAND,
            proposed_exit=ALLOWED_EXITS[FrictionRole.TRIGGER_BY_HAND][0],
            proposed_owner_workspace="loregarden",
        )
    )
    db_session.commit()

    assert db_session.exec(select(func.count()).select_from(WrongResult)).one() == 1
    assert db_session.exec(select(func.count()).select_from(FrictionLoop)).one() == 1


def test_no_friction_or_intervention_vocabulary_member_changed():
    """R1.4. A wrong result is a different AXIS, not a new role or cause.

    Pinned as tuples rather than by length: a member renamed in place keeps the
    count and breaks every stored row that named the old spelling.
    """
    assert tuple(m.value for m in FrictionRole) == (
        "retry",
        "judge",
        "approve",
        "carry_context",
        "trigger_by_hand",
        "stand_in",
        "unclassified",
    )
    assert tuple(m.value for m in FrictionExit) == (
        "delete_stale_rule",
        "change_nearest_artifact",
        "mechanical_check",
        "new_skill",
        "automatic_trigger",
        "global_rule",
        "advise_person",
    )
    assert set(ALLOWED_EXITS) == set(FrictionRole)
    assert "wrong_result" not in {m.value for m in InterventionCause}


def test_the_package_states_why_it_is_not_friction_nor_a_fourth_finding():
    """R1 constraint. The next hand will ask why there are two of these.

    `services/friction/__init__.py` forbids a fourth meaning of 'finding'; this
    package has to say, where that hand is standing, that it is the CORRECTNESS
    twin on an outcome axis rather than the effort one — otherwise someone being
    helpful merges them and the initiative is back to one instrument.
    """
    text = (PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8")

    assert "friction" in text
    assert "intervention" in text
    assert "finding" in text


def test_services_friction_is_not_edited_by_this_change():
    """R1 constraint / out of scope. The two records must stay separable.

    The friction package's own docstring forbids absorbing a second question, so
    the only friction-side change this ticket makes is the reader census in
    `test_friction_rollup.py`. A wrong-result import INSIDE that package is the
    shape this refuses.
    """
    leaked = [
        source.relative_to(PACKAGE).as_posix()
        for source in sorted((PACKAGE / "services" / "friction").rglob("*.py"))
        if "wrong_result" in source.read_text(encoding="utf-8")
    ]

    assert leaked == [], f"services/friction now knows about wrong results: {leaked}"


# =========================================================================== #
# R2 — the three answers on the row (AC2)
# =========================================================================== #


def test_completed_by_stores_the_settlement_spelling_verbatim(db_session, ticket):
    """R2.1 / AC2. `run:<run_code>`, not the agent id and not the stage.

    Two spellings for one actor make the join to the settlement that claimed the
    criterion met a guess, which is the drift AC2 exists to prevent.
    """
    file_wrong_result(db_session, ticket)

    (row,) = results(db_session)
    assert row.completed_by == THE_RUN
    (settlement,) = db_session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    assert row.completed_by == settlement.settled_by


@pytest.mark.parametrize("spelling", ["operator", "control_plane", "run:run_ae2603"])
def test_the_three_legal_completed_by_spellings_are_all_accepted(spelling):
    """R2.5 corrected / AC2. `operator` is EIGHT characters.

    MIN_ANSWER is 10, so a substance floor copied onto this field refuses a
    value the criterion pins as legal — the field is a closed spelling, not
    prose. This is the mutation a floor-shaped implementation passes everywhere
    else: `what_was_wrong` and `how_discovered` do owe the floor, and the
    natural edit applies it to all three.
    """
    assert len("operator") < MIN_ANSWER

    assert parse_wrong_result(record_values(completed_by=spelling)).completed_by == spelling


@pytest.mark.parametrize(
    "spelling",
    [
        "jacob",
        "agent:backend_implementer",
        "run:",
        "RUN:run_ae2603",
        "the control plane",
    ],
)
def test_a_completed_by_outside_the_three_spellings_is_refused(spelling):
    """R2.5 / AC2. A fourth spelling cannot be joined to a settlement at all.

    `run:` with no code and a capitalised `RUN:` are in the list deliberately:
    both look like the pinned shape and neither matches a stored `settled_by`.
    """
    message = refusal(record_values(completed_by=spelling))

    assert "completed_by" in message


@pytest.mark.parametrize("field", ["what_was_wrong", "how_discovered"])
@pytest.mark.parametrize("value", ["tbd", "<what was wrong>", ""])
def test_the_two_prose_answers_are_refused_when_they_name_nothing(field, value):
    """R2.5. A placeholder the prompt's own template left behind names nothing.

    The floor is IMPORTED from `fix_coverage`, so what counts as an answer here
    cannot drift from what counts in the three records that already share it.
    """
    message = refusal(record_values(**{field: value}))

    assert field in message


def test_the_substance_floor_is_imported_rather_than_restated():
    """R2.6. A local copy of 10 is the drift this import exists to prevent.

    Asserted on the SOURCE, because a module that reads the constant once and
    then compares against its own literal passes every behavioural test while
    holding the second answer the criterion forbids.
    """
    text = (PACKAGE_DIR / "schemas.py").read_text(encoding="utf-8")

    assert "fix_coverage" in text
    assert "MIN_ANSWER = " not in text, "a local MIN_ANSWER is the second answer to one floor"


@pytest.mark.parametrize("value", ["found_later", "LATER_TEST", "", "a person used it"])
def test_an_unknown_discovery_route_is_refused_naming_the_accepted_values(value):
    """R2.4. An agent handed a bare validation error cannot see the set it missed.

    Which is how the next filing becomes `unclassified` for the wrong reason.
    """
    message = refusal(record_values(discovered_by=value))

    assert "later_ticket" in message and "unclassified" in message


def test_an_unhashable_discovery_route_is_refused_rather_than_raising_from_hashing():
    """R2.4. Membership is tested against a TUPLE, not a set.

    A caller that sent a list where a member belongs is a refusal to word, not a
    `TypeError` whose message names neither the field nor the vocabulary.
    """
    message = refusal(record_values(discovered_by=["later_test"]))

    assert "discovered_by" in message


def test_a_criterion_the_ticket_really_has_is_stored_verbatim_and_linked(db_session, ticket):
    """R2.1. The criterion text as the TICKET stores it, resolved to its settlement."""
    file_wrong_result(db_session, ticket)

    (row,) = results(db_session)
    (settlement,) = db_session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    assert row.criterion == THE_CRITERION
    assert row.criterion_settlement_id == settlement.id


def test_a_criterion_the_ticket_names_but_never_settled_is_still_accepted(
    db_session, workspace, milestone
):
    """R2.1's other half, and a mutation nothing else kills.

    The raise is keyed on THE TICKET not having the criterion (AC2's words);
    resolving the settlement is a separate step. An implementation that
    validates against `criterion_settlements` instead refuses a criterion the
    ticket really carries — and a ticket whose criteria were never settled is
    exactly the completed-and-wrong case the instrument is for.
    """
    unsettled = completed_leaf(db_session, workspace, milestone, "lg-outcome-t-unsettled")

    file_wrong_result(db_session, unsettled)

    (row,) = results(db_session)
    assert row.criterion == THE_CRITERION
    assert row.criterion_settlement_id is None


def test_naming_a_criterion_the_ticket_does_not_have_raises(db_session, ticket):
    """R2.2. Such a record could never be read back, so it is refused at the write.

    The message names the criterion it could not find: an agent told only "invalid"
    re-files the same wrong text.
    """
    with pytest.raises(ValueError) as excinfo:
        file_wrong_result(db_session, ticket, criterion="A criterion this ticket never had")

    assert "A criterion this ticket never had" in str(excinfo.value)
    assert results(db_session) == []


def test_a_blank_criterion_succeeds_and_is_reported_as_uncovered(db_session, ticket):
    """R2.3 / AC2. THE BLANK IS THE POINT, not an error.

    A defect no criterion covered is the case CLAUDE.md records about ticket 546
    and the one this instrument exists to capture. Refusing it would make the
    instrument refuse the only finding shape the ticket was written for, and
    every other test here would still pass.
    """
    answer = file_wrong_result(db_session, ticket, criterion="")

    (row,) = results(db_session)
    assert row.criterion == ""
    assert row.criterion_settlement_id is None
    assert answer["uncovered_by_any_criterion"] is True


def test_the_filing_run_is_stored_as_given_and_unvalidated(db_session, ticket):
    """R2 constraint. A filing from a chat turn, or from a stage whose run row is
    not written yet, is a filing the criteria ask for rather than one to refuse."""
    file_wrong_result(db_session, ticket, run_id="run_not_in_the_database")

    (row,) = results(db_session)
    assert row.run_id == "run_not_in_the_database"


def test_an_unknown_ticket_is_refused_naming_the_id(db_session, ticket):
    """R2. The record is keyed by ticket_id; a filing that names no real ticket
    cannot be read back from any initiative's reporting."""
    with pytest.raises(ValueError) as excinfo:
        file_wrong_result(db_session, ticket, ticket_id="lg-no-such-ticket-9999")

    assert "lg-no-such-ticket-9999" in str(excinfo.value)
    assert results(db_session) == []


def test_an_unknown_field_is_refused_rather_than_silently_dropped(db_session, ticket):
    """R2 constraint (`extra='forbid'`). A misspelled field accepted and dropped
    stores a record missing the answer the agent believed it gave."""
    message = refusal(record_values(discovered_how="a later ticket"))

    assert "discovered_how" in message


# =========================================================================== #
# R3 — one identity per defect, and a later filing only fills blanks (AC1, AC2)
# =========================================================================== #


def test_the_same_statement_filed_twice_writes_one_row_and_advances_last_seen(db_session, ticket):
    """R3.2. A recurrence is the NORMAL path: insert-or-get, never insert-or-raise.

    The second filing differs only in whitespace, which the identity normalizes,
    so a build that keys on the raw string writes two rows here.
    """
    file_wrong_result(db_session, ticket)
    (first,) = results(db_session)
    first_seen, was_last = first.first_seen_at, first.last_seen_at

    file_wrong_result(db_session, ticket, what_was_wrong=f"  {WRONG_RESULT['what_was_wrong']}   ")

    (row,) = results(db_session)
    assert row.first_seen_at == first_seen
    assert row.last_seen_at >= was_last


@pytest.mark.parametrize(
    "variant",
    [
        "the suite exited 0 after collecting no tests at all.",
        "The suite exited 0 after collecting no tests at all",
        "the suite exited 0 after collecting no tests",
    ],
)
def test_statements_differing_in_punctuation_case_or_words_are_separate_defects(
    db_session, ticket, variant
):
    """R3.1 / risk 4. A folding identity merges unrelated defects.

    The first write always looks right and the count lies DOWNWARD, invisibly —
    and an over-counted defect is visible to the operator while an under-counted
    one is not. Case and punctuation are significant, which is the honest default.
    """
    file_wrong_result(db_session, ticket)

    file_wrong_result(db_session, ticket, what_was_wrong=variant)

    assert len(results(db_session)) == 2


def test_the_same_statement_on_two_tickets_is_two_defects(db_session, ticket, workspace, milestone):
    """R3. Identity is the statement SCOPED TO ITS TICKET.

    "a suite that collected nothing exited 0" is true of more than one ticket,
    and merging them would file the second ticket's defect onto the first — which
    then reads back from the roll-up against a ticket that never had it.
    """
    other = completed_leaf(db_session, workspace, milestone, "lg-outcome-t-2")
    settle(db_session, other)

    file_wrong_result(db_session, ticket)
    file_wrong_result(db_session, other)

    assert {row.ticket_id for row in results(db_session)} == {ticket.id, other.id}


def test_a_later_filing_fills_a_blank_criterion_but_never_changes_a_set_one(
    db_session, workspace, milestone
):
    """R3.3. A defect first filed as uncovered may later be traced to a criterion.

    Without the fill, a record whose first filing knew less stays uncovered
    forever and the uncovered count is unrepairable. Without the second half,
    the row becomes last-writer-wins, which is the quiet way a count starts lying.
    """
    target = completed_leaf(
        db_session,
        workspace,
        milestone,
        "lg-outcome-t-fill",
        criteria=[THE_CRITERION, "A second criterion the ticket also carries"],
    )
    settle(db_session, target)

    file_wrong_result(db_session, target, criterion="")
    file_wrong_result(db_session, target, criterion=THE_CRITERION)

    (row,) = results(db_session)
    assert row.criterion == THE_CRITERION
    assert row.criterion_settlement_id is not None

    file_wrong_result(db_session, target, criterion="A second criterion the ticket also carries")

    (row,) = results(db_session)
    assert row.criterion == THE_CRITERION, "a set criterion was overwritten by a later filing"
    assert len(results(db_session)) == 1


def test_the_identity_slug_is_imported_rather_than_defined_locally():
    """R3.4. `claim_slug` is a readable prefix plus a digest of the WHOLE statement.

    A copy forks the day that one changes, and a truncating or folding copy
    merges unrelated defects while passing its own tests. Asserted on the source,
    because a module can import the real one and still compute its own key.
    """
    text = (PACKAGE_DIR / "record.py").read_text(encoding="utf-8")
    tree = parse_source(text)

    assert "claim_slug" in text
    assert "asserted_not_proven" in text
    defined = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and ("slug" in node.name or "digest" in node.name)
    }
    assert defined == set(), f"a local identity derivation beside the imported one: {defined}"
    assert "hashlib" not in text, "a second digest is a second identity"


def test_filing_creates_no_ticket_and_writes_no_artifact_row(db_session, ticket):
    """R4 / AC5's first half. "Evidence, not a workflow transition" starts here.

    The full prohibition — state, revision, stage and settlements — is asserted
    directly next door in `test_wrong_result_not_a_transition.py`.
    """
    before = db_session.exec(select(func.count()).select_from(Ticket)).one()

    file_wrong_result(db_session, ticket)

    assert db_session.exec(select(func.count()).select_from(Ticket)).one() == before


def test_a_criterion_copied_with_surrounding_whitespace_still_resolves(db_session, ticket):
    """R2.1 edge. An agent copies the criterion out of the ticket, newline and all.

    `str_strip_whitespace=True` is what makes the copy resolve; without it the
    filing raises naming a criterion the ticket visibly does have, and the agent
    cannot see the difference between the two strings to fix it.
    """
    file_wrong_result(db_session, ticket, criterion=f"  {THE_CRITERION}\n")

    (row,) = results(db_session)
    assert row.criterion == THE_CRITERION
    assert row.criterion_settlement_id is not None


def test_a_later_filing_never_rewrites_an_answer_the_row_already_carries(db_session, ticket):
    """R3's third constraint, in full: "it never changes a value already set".

    **The mutation this kills.** The amendment branch guards `criterion`, and
    the four tests above assert that guard. Nothing asserted the other four
    answers, so an implementation that wrote every field through on a recurrence
    — the natural edit, and the one a reader of the docstring's three bullets
    would make — passed the whole suite. It is last-writer-wins on exactly the
    columns AC2 collects: `completed_by` (which the settlement join reads
    through), `discovered_by`, `how_discovered` and
    `could_a_check_have_caught_it`.

    It matters most where it is least visible. A recurrence is normally filed by
    a LATER run than the one that first saw the defect, so under last-writer-wins
    the row's `completed_by` drifts to whatever ran most recently and the panel's
    "Completed by" column stops naming what completed the wrong work at all.
    """
    file_wrong_result(db_session, ticket)
    (first,) = results(db_session)
    as_filed = (
        first.completed_by,
        first.discovered_by,
        first.how_discovered,
        first.could_a_check_have_caught_it,
    )

    # The same defect, re-filed by a different run that answered every question
    # differently. Only `last_seen_at` and a blank criterion may move.
    file_wrong_result(
        db_session,
        ticket,
        completed_by="operator",
        discovered_by="person_used_it",
        how_discovered="a person ran it by hand and it did not do what the ticket claimed",
        could_a_check_have_caught_it=False,
    )

    (row,) = results(db_session)
    db_session.refresh(row)
    assert (
        row.completed_by,
        row.discovered_by,
        row.how_discovered,
        row.could_a_check_have_caught_it,
    ) == as_filed
    assert row.last_seen_at >= first.first_seen_at


def test_a_recurrence_naming_a_criterion_the_ticket_lacks_is_refused_too(db_session, ticket):
    """R2.2 on the SECOND filing: the refusal is not insert-only.

    **The mutation this kills.** Resolution is cheap to move inside the
    `row is None` branch — it is only needed there on the happy path — and the
    whole suite stays green, because every existing resolution test files once.
    A filing that names a criterion the ticket does not have would then be
    ACCEPTED whenever that defect had been filed before, which is the common
    case: the second filing of a defect is the one that proves it recurs, so the
    refusal would hold for the rare path and lapse on the normal one.
    """
    file_wrong_result(db_session, ticket)

    with pytest.raises(ValueError) as excinfo:
        file_wrong_result(db_session, ticket, criterion="A criterion this ticket never carried")

    assert "A criterion this ticket never carried" in str(excinfo.value)
    (row,) = results(db_session)
    assert row.criterion == THE_CRITERION, "the refused filing changed the stored criterion"
