"""The three record tools as operations, and the four ways that move goes wrong quietly.

lg-carry-product-2941. `loregarden_record_visual_qa_result`,
`loregarden_record_ux_answers` and `loregarden_record_fix_coverage` share one
shape — a Pydantic record validated on write, read back by a `missing_*` fold —
and all three were in `tests/operation_ledger/mcp_tools.txt` because
`run_operation` validates before the handler runs, so a `ValidationError` could
not name the ticket. These pin the seam that makes them expressible, and the
three failures that would otherwise land green:

* **The half-move** (AC2). `mcp/tools.py` consults `EXTENDED_TOOLS` BEFORE
  `execute_operation_tool`, so a tool left in `tool_registry.py` keeps running
  its old handler while `OPERATION_TOOLS` claims it is an operation: the ratchet
  passes and every other test passes. Nothing in the tree asserted the two
  tables are disjoint.
* **The leaked `Call` field** (AC9). The readers parse stored content back
  through the record model, which forbids extras, and are documented to RAISE
  naming the row rather than return None. One `ticket_id` key in `content_json`
  turns every row written after this change into a permanent unclearable hold.
* **The widened refusal** (AC3b/AC3c). A ticket lookup on the validation-failure
  path of every operation would add a database read to ~20 failure paths and
  change their exception type; a lookup that replaces the original
  `ValidationError` tells a caller its ticket id is unknown when its real
  mistake was a bad payload.
* **The flat mirror** (AC7). Each args model is the record model SUBCLASSED, so
  a field added to a record cannot be missing from the tool —
  `services/operations/asserted_claims.py` is the counter-example, not the model.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest
from loregarden.mcp.operation_tools import (
    OPERATION_TOOLS,
    TOOL_SHAPES,
    operation_tool_schema,
)
from loregarden.mcp.tool_registry import EXTENDED_TOOLS
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Artifact, ArtifactKind, Ticket, WorkItemType
from loregarden.services.fix_coverage import FixCoverage, latest_fix_coverage
from loregarden.services.operations import Caller, OperationId, Transport
from loregarden.services.operations.call import OPERATIONS, run_operation
from loregarden.services.operations.spec import Operation
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.ux_answers import UxAnswers, latest_ux_answers
from loregarden.services.visual_qa_result import VisualQaResult, latest_visual_qa_result
from pydantic import ValidationError
from sqlalchemy import event
from sqlmodel import Session, col, select
from tests.factories import make_ticket, make_workspace
from tests.test_visual_qa_result_record import _payload as _visual_payload

VISUAL = "loregarden_record_visual_qa_result"
UX = "loregarden_record_ux_answers"
FIX = "loregarden_record_fix_coverage"
THREE = (VISUAL, UX, FIX)

#: The subject each tool's refusal is worded with. One hardcoded subject in
#: `run_operation` would change two of the three messages, so the subject
#: travels with the declaration (lg-carry-product-2941 AC3, RK4).
SUBJECTS = {
    VISUAL: "Visual QA result",
    UX: "UX answers",
    FIX: "Fix coverage",
}

LEDGER = Path(__file__).resolve().parent / "operation_ledger" / "mcp_tools.txt"

#: The 35 lines of frozen debt this ticket does not touch. Pinned by name, not
#: by count: a ticket that removes its three and one other would still leave 35.
LEDGER_KEEPS = frozenset(
    {
        "loregarden_append_checkpoint",
        "loregarden_append_learning",
        "loregarden_attach_evidence",
        "loregarden_begin_external_stage",
        "loregarden_branch_moves",
        "loregarden_decide_finding",
        "loregarden_defer_ticket",
        "loregarden_doctor",
        "loregarden_fetch_reference",
        "loregarden_finish_external_stage",
        "loregarden_invoke_ui_action",
        "loregarden_land_ticket",
        "loregarden_list_ui_actions",
        "loregarden_move_ticket_workspace",
        "loregarden_pin_stage_agent",
        "loregarden_propose_feature_criteria",
        "loregarden_propose_initiative_schedule",
        "loregarden_read_artifact",
        "loregarden_register_chat_wait",
        "loregarden_release_docker_capacity",
        "loregarden_renew_docker_lease",
        "loregarden_research_repo",
        "loregarden_reserve_docker_capacity",
        "loregarden_search_memory",
        "loregarden_search_prior_work",
        "loregarden_search_reference",
        "loregarden_settle_criterion",
        "loregarden_supersede_ticket",
        "loregarden_survey_pass",
        "loregarden_survey_record",
        "loregarden_survey_write",
        "loregarden_upsert_blog_post",
        "loregarden_upsert_memory",
        "loregarden_write_document",
        "loregarden_write_handoff",
    }
)

_UX_ANSWERS = {
    "question": "Which review captures belong to this ticket, and what did each show?",
    "action": "Open the capture a row names",
    "real_data": "11 captures on the sandbox snapshot, the largest ticket carrying 4",
}

_FIX_ANSWERS = {
    "existing": "0 rows: `select count(*) from artifacts where content_json = ''` on live",
    "reentry": "`every_block_is_settled` reports a block written around settle_block",
    "prevention": "server/tests/test_invariants.py::test_invariant_names_are_unique",
    "learning": "A record written outside its one writer reads as decided when nobody decided",
}

_MCP = Caller(transport=Transport.MCP)

#: Stands in for a ticket id while the parametrisations are collected.
_ANY_TICKET = "lg-record-tools-1"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    """A bug, so the fix-coverage tool's own stage rules are satisfied too."""
    workspace = make_workspace(db_session, slug="tinkercg", repo_path=str(tmp_path))
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-record-tools-1",
        work_item_type=WorkItemType.BUG,
    )


def _ledger() -> set[str]:
    return {line for line in LEDGER.read_text(encoding="utf-8").splitlines() if line}


def _operation(tool: str) -> Operation:
    return OPERATIONS[OPERATION_TOOLS[tool]]


def _stored(session: Session, ticket: Ticket, kind: ArtifactKind) -> dict:
    """The newest artifact of `kind`, parsed as it sits in the row."""
    artifact = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == kind)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    assert artifact is not None, f"nothing of kind {kind} was stored"
    return json.loads(artifact.content_json or "{}")


# ---- AC1: the ratchet is met rather than paid ----------------------------------------


@pytest.mark.parametrize("tool", THREE)
def test_each_record_tool_is_an_operation_and_has_left_the_ledger(tool: str):
    assert tool in OPERATION_TOOLS, f"{tool} must be a key of mcp/operation_tools.OPERATION_TOOLS"
    assert tool not in _ledger()


def test_the_ledgers_other_thirty_five_lines_are_untouched():
    """The ledger only shrinks, and only by this ticket's three.

    Named rather than counted: removing the three and one more would still leave
    a 35-line file, and the line removed by accident is debt nobody notices is
    unpaid.
    """
    assert _ledger() == LEDGER_KEEPS


# ---- AC2: the half-move that stays green ---------------------------------------------


def test_the_operation_table_and_the_extended_table_share_no_name():
    """`execute_tool` consults `EXTENDED_TOOLS` BEFORE `execute_operation_tool`.

    So a tool in both tables runs its OLD handler while `OPERATION_TOOLS` claims
    it is an operation: the ratchet passes, the schema test passes, and nothing
    is on the seam. This is the only assertion in the tree that fails for that.
    """
    both = sorted(set(OPERATION_TOOLS) & set(EXTENDED_TOOLS))
    assert not both, f"an operation's tool may not also be table-dispatched: {both}"


@pytest.mark.parametrize("tool", THREE)
def test_no_record_tool_is_table_dispatched_any_more(tool: str):
    assert tool not in EXTENDED_TOOLS


# ---- AC3: how an operation names the ticket in a validation failure ------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "reasons"),
    [
        (
            VISUAL,
            {
                # The record's four fields with no default, so the only refusals
                # are the two sent badly and the count is the one under test.
                "workspace_slug": "tinkercg",
                "instance_template": "tinkercg/web",
                "console_errors": [],
                "outcome": [],
                "fidelity": [],
            },
            [
                "Input should be 'pass', 'findings' or 'not_captured'",
                "Input should be 'full_page', 'bounded_regions' or 'not_claimed'",
            ],
        ),
        (UX, {"question": [], "action": []}, ["Input should be a valid string"] * 2),
        (FIX, {"existing": [], "reentry": []}, ["Input should be a valid string"] * 2),
    ],
)
def test_a_declaring_operations_refusal_names_the_ticket_and_every_reason(
    db_session: Session, ticket: Ticket, tool: str, arguments: dict, reasons: list[str]
):
    """AC3(a), as one exact message rather than a substring match.

    Three mutants die here that a `ticket.external_id in str(exc)` test lets
    live: joining only `errors()[0]` (one reason), joining with ", " instead of
    "; ", and wording every subject the same.
    """
    with pytest.raises(ValueError) as caught:
        run_operation(
            db_session,
            OPERATION_TOOLS[tool],
            {"ticket_id": ticket.external_id, **arguments},
            _MCP,
        )

    expected = "; ".join(reasons)
    assert str(caught.value) == (
        f"{SUBJECTS[tool]} for {ticket.external_id} not recorded: {expected}"
    )


@pytest.mark.parametrize("tool", THREE)
def test_the_refusal_is_a_value_error_the_pinned_tests_can_catch(
    db_session: Session, ticket: Ticket, tool: str
):
    """Every pinned write-time test uses `pytest.raises(ValueError)`.

    `pydantic.ValidationError` is itself a `ValueError`, so the only thing the
    wrapper owes is the id in the message — but a wrapper raised as a
    `RuntimeError` would pass a test that only read the message.
    """
    with pytest.raises(ValueError) as caught:
        run_operation(db_session, OPERATION_TOOLS[tool], {"ticket_id": ticket.external_id}, _MCP)

    assert type(caught.value) is ValueError, (
        "a declaring operation's refusal is re-raised as ValueError, not the raw ValidationError"
    )
    assert ticket.external_id in str(caught.value)


@contextmanager
def _statements(session: Session) -> Iterator[list[str]]:
    """The SQL a block runs, so "no database read is added" is measured."""
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_rest) -> None:
        seen.append(statement)

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(bind, "before_cursor_execute", record)


def _validation_failing_operations() -> list[OperationId]:
    """Every operation whose args model refuses an empty payload, bar the three.

    Those are the ~20 failure paths AC3(b) protects: an opt-in declaration
    leaves each of them byte-identical, where a sniff for a `ticket_id` key
    would change the type and the message of all of them and add a database
    read to each.
    """
    # `.get`: this list is built at collection time, and a module that cannot be
    # collected reports one error instead of the criterion each test pins.
    declaring = {OPERATION_TOOLS.get(tool) for tool in THREE}
    failing = []
    for operation_id, operation in OPERATIONS.items():
        if operation_id in declaring:
            continue
        try:
            operation.args.model_validate({})
        except ValidationError:
            failing.append(operation_id)
    return sorted(failing, key=lambda member: member.value)


@pytest.mark.parametrize(
    "operation_id", _validation_failing_operations(), ids=lambda member: member.value
)
def test_an_operation_that_does_not_declare_it_is_unchanged_on_that_path(
    db_session: Session, operation_id: OperationId
):
    """AC3(b): same exception, same message, and no ticket resolution attempted."""
    operation = OPERATIONS[operation_id]
    transport = next(
        transport
        for transport in (Transport.MCP, Transport.CLI, Transport.REST)
        if transport not in operation.unavailable_on
    )
    with pytest.raises(ValidationError) as direct:
        operation.args.model_validate({})

    with (
        mock.patch.object(
            OrchestrationCallbackService, "resolve_ticket", side_effect=AssertionError
        ) as resolve,
        _statements(db_session) as counted,
        pytest.raises(ValidationError) as through,
    ):
        run_operation(db_session, operation.id, {}, Caller(transport=transport))

    assert str(through.value) == str(direct.value)
    resolve.assert_not_called()
    # Counted as well as mocked: a lookup written against another helper
    # (`ticket_ids.resolve_one`, a bare `session.get`) would leave
    # `resolve_ticket` untouched and still put a query on ~20 failure paths.
    assert counted == [], counted


@pytest.mark.parametrize("tool", THREE)
def test_a_declaring_operation_reads_the_ticket_only_to_word_its_refusal(
    db_session: Session, ticket: Ticket, tool: str
):
    """The other side of AC3(b): the read happens where it was declared.

    Paired with the test above so the pair, not either half, says what opt-in
    means — a declaration that resolved nothing would pass that test and fail
    to name the ticket here.
    """
    with _statements(db_session) as counted, pytest.raises(ValueError) as caught:
        run_operation(db_session, OPERATION_TOOLS[tool], {"ticket_id": ticket.external_id}, _MCP)

    assert ticket.external_id in str(caught.value)
    assert counted, "the declaring operation resolves its ticket to name it"


def _ticket_scoped_operations() -> list[OperationId]:
    """Non-declaring operations that take a `ticket_id` and refuse the id alone.

    16 operation modules declare a `ticket_id` field. These are the ones a sniff
    for that KEY would change and the test above would not catch, because an
    empty payload carries no `ticket_id` to sniff for.
    """
    declaring = {OPERATION_TOOLS.get(tool) for tool in THREE}
    scoped = []
    for operation_id, operation in OPERATIONS.items():
        if operation_id in declaring or "ticket_id" not in operation.args.model_fields:
            continue
        try:
            operation.args.model_validate({"ticket_id": _ANY_TICKET})
        except ValidationError:
            scoped.append(operation_id)
    return sorted(scoped, key=lambda member: member.value)


@pytest.mark.parametrize(
    "operation_id", _ticket_scoped_operations(), ids=lambda member: member.value
)
def test_a_ticket_id_alone_does_not_buy_an_operation_the_ticket_named_refusal(
    db_session: Session, ticket: Ticket, operation_id: OperationId
):
    """The anti-sniff case: declaring it is opt-in, not "has a ticket_id key".

    A sniff implementation (`if "ticket_id" in arguments: resolve and re-word`)
    passes every other test in this file, because the empty payloads above carry
    no `ticket_id`. Here each of these operations is called WITH a resolvable
    one, and must still raise the plain `ValidationError`, unchanged and with no
    query behind it.
    """
    operation = OPERATIONS[operation_id]
    transport = next(
        transport
        for transport in (Transport.MCP, Transport.CLI, Transport.REST)
        if transport not in operation.unavailable_on
    )
    arguments = {"ticket_id": ticket.external_id}
    with pytest.raises(ValidationError) as direct:
        operation.args.model_validate(arguments)

    with _statements(db_session) as counted, pytest.raises(ValidationError) as through:
        run_operation(db_session, operation_id, arguments, Caller(transport=transport))

    assert str(through.value) == str(direct.value)
    assert counted == [], counted


@pytest.mark.parametrize("ticket_id", [None, "", "   ", "lg-no-such-ticket-99999"])
@pytest.mark.parametrize("tool", THREE)
def test_an_unresolvable_ticket_leaves_the_original_validation_error(
    db_session: Session, tool: str, ticket_id: str | None
):
    """AC3(c). A caller whose real mistake was a bad payload must not be told
    only that its ticket id is unknown — the lookup is best-effort WORDING, and
    a failed lookup re-raises what the model said."""
    bad = {"outcome": [], "question": [], "existing": []}
    fields = _operation(tool).args.model_fields
    arguments: dict = {key: value for key, value in bad.items() if key in fields}
    if ticket_id is not None:
        arguments["ticket_id"] = ticket_id

    with pytest.raises(ValidationError) as caught:
        run_operation(db_session, OPERATION_TOOLS[tool], arguments, _MCP)

    assert "not recorded" not in str(caught.value)


# ---- AC7: the args model is the record model, subclassed -----------------------------


@pytest.mark.parametrize(
    ("tool", "record", "added"),
    [
        (VISUAL, VisualQaResult, {"ticket_id", "built_surface"}),
        (UX, UxAnswers, {"ticket_id"}),
        (FIX, FixCoverage, {"ticket_id"}),
    ],
)
def test_each_call_model_is_its_record_model_subclassed(tool: str, record: type, added: set[str]):
    """A flat mirror drifts one way: a field added to the record and not to the
    Call is silently unreachable through the tool, which is what the operations
    table exists to stop."""
    call = _operation(tool).args

    assert issubclass(call, record), f"{call.__name__} must extend {record.__name__}"
    assert set(call.model_fields) - set(record.model_fields) == added
    assert set(record.model_fields) <= set(call.model_fields)


def test_the_visual_lanes_amendment_block_is_not_a_field_of_the_record():
    """`built_surface` is the lane's amendment to the DESIGN record, written by
    `amend_with_built_surface` and nothing else. On `VisualQaResult` it would be
    a second place the as-built half could be written."""
    assert "built_surface" not in VisualQaResult.model_fields
    assert "built_surface" in _operation(VISUAL).args.model_fields


# ---- AC9: the stored row carries the record's fields only ----------------------------


def test_the_stored_visual_row_carries_no_call_field_and_reads_back(
    db_session: Session, ticket: Ticket
):
    """The highest-cost mistake available in this change, and a quiet one.

    `latest_visual_qa_result` parses the row back through a model that FORBIDS
    extras and is documented to raise naming the row rather than return None, so
    one leaked `Call` field makes `missing_visual_qa_result` a permanent
    unclearable hold on every ticket recorded after it.
    """
    payload = _visual_payload()
    execute_tool(db_session, VISUAL, {"ticket_id": ticket.external_id, **payload})

    content = _stored(db_session, ticket, ArtifactKind.VISUAL_QA_RESULT)
    assert "ticket_id" not in content
    assert "built_surface" not in content
    stored = latest_visual_qa_result(db_session, ticket)
    expected = VisualQaResult.model_validate(payload)
    assert stored is not None
    assert stored.capture_declared_when_recorded is not None
    assert stored.model_copy(update={"capture_declared_when_recorded": None}) == expected


def test_the_stored_ux_row_carries_no_call_field_and_reads_back(
    db_session: Session, ticket: Ticket
):
    execute_tool(db_session, UX, {"ticket_id": ticket.external_id, **_UX_ANSWERS})

    content = _stored(db_session, ticket, ArtifactKind.UX_ANSWERS)
    assert "ticket_id" not in content
    # A stored `"built_surface": null` reads as the design stage having answered
    # the visual lane's half of the record, which is the one thing its door must
    # not be able to say: an absent section is ABSENT, not null.
    assert "built_surface" not in content
    assert latest_ux_answers(db_session, ticket) == UxAnswers.model_validate(_UX_ANSWERS)


def test_the_stored_fix_coverage_row_carries_no_call_field_and_reads_back(
    db_session: Session, ticket: Ticket
):
    execute_tool(db_session, FIX, {"ticket_id": ticket.external_id, **_FIX_ANSWERS})

    content = _stored(db_session, ticket, ArtifactKind.FIX_COVERAGE)
    assert "ticket_id" not in content
    assert latest_fix_coverage(db_session, ticket) == FixCoverage.model_validate(_FIX_ANSWERS)


@pytest.mark.parametrize("tool", THREE)
def test_no_record_tool_stores_an_argument_the_record_does_not_declare(
    db_session: Session, ticket: Ticket, tool: str
):
    """The general form of the three above: whatever the Call adds, the row
    carries the record's own field names and nothing else."""
    payloads = {VISUAL: _visual_payload(), UX: dict(_UX_ANSWERS), FIX: dict(_FIX_ANSWERS)}
    kinds = {
        VISUAL: ArtifactKind.VISUAL_QA_RESULT,
        UX: ArtifactKind.UX_ANSWERS,
        FIX: ArtifactKind.FIX_COVERAGE,
    }
    records = {VISUAL: VisualQaResult, UX: UxAnswers, FIX: FixCoverage}

    execute_tool(db_session, tool, {"ticket_id": ticket.external_id, **payloads[tool]})

    content = _stored(db_session, ticket, kinds[tool])
    assert set(content) <= set(records[tool].model_fields), (
        f"{tool} stored keys the record does not declare: "
        f"{sorted(set(content) - set(records[tool].model_fields))}"
    )


# ---- AC8: the design stage's door still carries no as-built field --------------------


@pytest.mark.parametrize("field", ["built_surface", "revision"])
def test_the_design_recording_tool_hides_the_as_built_fields(field: str):
    """`UxAnswers` carries both because the lane's amendment re-validates the
    composed record; the design stage's door must not offer either."""
    assert field in UxAnswers.model_fields
    assert field in TOOL_SHAPES[UX].hidden
    assert field not in operation_tool_schema(UX)["properties"]


@pytest.mark.parametrize("field", ["built_surface", "revision"])
def test_the_design_tool_refuses_an_as_built_field_by_name(
    db_session: Session, ticket: Ticket, field: str
):
    """Refused rather than dropped. Today the handler projects a field list, so
    a `built_surface` argument is silently discarded — and a field dropped in
    silence is one the caller believes it recorded."""
    with pytest.raises(ValueError, match=f"does not take {field}"):
        execute_tool(db_session, UX, {"ticket_id": ticket.external_id, **_UX_ANSWERS, field: 1})

    assert latest_ux_answers(db_session, ticket) is None


# ---- AC11: the field prose lives on the model that DECLARES the field ----------------


@pytest.mark.parametrize(
    ("record", "tool"), [(VisualQaResult, VISUAL), (UxAnswers, UX), (FixCoverage, FIX)]
)
def test_every_record_field_is_described_on_the_record_model(record: type, tool: str):
    """`use_attribute_docstrings=True` on a subclass does NOT reach fields the
    parent declared, so descriptions added on the `Call` would leave every
    inherited field undescribed in the generated schema — and a record model
    re-declaring its own fields on the Call is the flat mirror AC7 forbids."""
    offered = set(operation_tool_schema(tool)["properties"]) & set(record.model_fields)
    undescribed = sorted(name for name in offered if not record.model_fields[name].description)

    assert offered, f"{tool} advertises no field of {record.__name__}"
    assert not undescribed, f"{record.__name__}: describe {undescribed} where they are declared"


# ---- AC12: the mechanism this ticket replaces is gone --------------------------------


@pytest.mark.parametrize(
    "module",
    [
        "loregarden.mcp.visual_qa_tools",
        "loregarden.mcp.ux_answers_tools",
        "loregarden.mcp.fix_coverage_tools",
    ],
)
def test_the_three_modules_export_no_handlers_dict(module: str):
    imported = __import__(module, fromlist=["HANDLERS"])

    assert not hasattr(imported, "HANDLERS"), (
        f"{module}.HANDLERS is the table dispatch this ticket replaces"
    )


def test_nothing_imports_a_handlers_dict_from_the_three_modules():
    """Read from the source rather than by importing: a module that still
    imports the name fails at import time, but a module nobody imports in this
    run would not."""
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in sorted((*root.glob("loregarden/**/*.py"), *root.glob("tests/**/*.py"))):
        text = path.read_text(encoding="utf-8")
        for module in ("visual_qa_tools", "ux_answers_tools", "fix_coverage_tools"):
            if f"{module} import HANDLERS" in text or f"{module}.HANDLERS" in text:
                offenders.append(f"{path.relative_to(root)} -> {module}")
    assert not offenders, offenders
