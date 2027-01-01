"""A visual review of a TERMINAL: a command, its exit code, and the bytes on each stream.

lg-carry-product-3292. `VisualReviewSurface` had two members, and a ticket whose
ui-design stage decided a terminal surface (a CLI refusal message, an exit code,
the bytes on stdout and stderr) had neither — so no record its review stage
admitted could be honestly written, and the stage was passable only by a false
one. lg-carry-product-825 sat at `implement` for two rounds on exactly that,
with its code work complete and measured in detail (exit 2, stdout 0 bytes,
stderr one line of 923 bytes).

**The defect is the class, not the instance.** An unenumerated member of a
closed vocabulary falls into a default branch that owes evidence it cannot
produce. So the tests below are not only "the terminal surface exists": the
last section walks `VisualReviewSurface` itself and asserts every member has a
decided answer to "does this surface drive an instance?", its own record-validator
branch, and its own hold sentence — so a FOURTH member added later fails a test
rather than silently inheriting the browser path.

Spec: artifact cb90030d-72bd-4e17-b15a-56fa9745cadc. The words the lane and the
operator read are decided in 5c892686-2b44-480c-9156-8ab4d65daf8c (D1-D4) and
are asserted here verbatim, because a terminal lane told to send viewports
rebuilds this ticket's trap one layer down, in copy rather than in code.

Every string naming a surface is built from the enum member rather than written
as a literal: `py_organization_check`'s string-vocabulary rule refuses a bare
duplicate of an enum member's value, and a literal would also drift from the
member the moment one is renamed.
"""

from __future__ import annotations

import inspect
import json
import re
import textwrap
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.tools import execute_tool
from loregarden.mcp.visual_qa_tools import VISUAL_QA_TOOL_DEFINITIONS
from loregarden.models.domain import (
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
    VisualReviewSurface,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
    review_surface_enums,
    schemas,
)
from loregarden.services import ux_answers
from loregarden.services import visual_qa_result as visual_qa_result_module
from loregarden.services.visual_qa_result import (
    FidelityClaim,
    VisualQaOutcome,
    VisualQaResult,
    latest_visual_qa_result,
    missing_visual_qa_result,
    visual_qa_environment_fault,
)
from loregarden.services.workflow_state import initial_stages_json
from pydantic import ValidationError
from sqlmodel import Session

# `_lane_status` is the rendered-asset module's, not a copy: both modules park a
# ticket on a stage keyed `visual-review` run by the visual lane, so a second
# spelling of "what verdict does this lane's claimed pass get" is two places to
# fix when `collect_signals` changes its signature.
from tests.test_visual_qa_rendered_asset import _lane_status
from tests.test_visual_qa_result_record import (
    _capture,
    _payload,
    capture_ids_cited,
    store_captures,
)

REVIEW = "visual-review"
RECORD_TOOL = "loregarden_record_visual_qa_result"
WORKSPACE = "cliworks"

#: lg-carry-product-825's own measurements, which this shape exists to carry:
#: exit 2, nothing on stdout, one 923-byte line of refusal copy on stderr.
COMMAND = "uv run loregarden-cli mcp call loregarden_get_ticket ticket_id=lg-carry-product-825"
EXIT_CODE = 2
STDOUT_BYTES = 0
STDERR_BYTES = 923
DECIDED_COPY = ["Reading a ticket does not create a worktree; run it from any checkout."]


def _terminal_block(**overrides) -> dict:
    block = {
        "command": COMMAND,
        "exit_code": EXIT_CODE,
        "stdout_bytes": STDOUT_BYTES,
        "stderr_bytes": STDERR_BYTES,
    }
    block.update(overrides)
    return block


def _terminal_payload(**overrides) -> dict:
    """A terminal record that passes every validator.

    No instance, no viewport, no measured capture and NO capture_id: the capture
    store holds images only (`review_kit.MAX_CAPTURE_BYTES` over PNG/JPEG/GIF/
    WebP), so a terminal lane has no id it could honestly cite and the terminal
    block itself is the evidence (D3).
    """
    payload = _payload(
        workspace_slug=WORKSPACE,
        surface=VisualReviewSurface.TERMINAL,
        instance_template="",
        viewports=[],
        fidelity=FidelityClaim.NOT_CLAIMED,
        reference=None,
        implementation=None,
        compared_regions=[],
        evidence_capture_ids=[],
        decided_copy_compared=list(DECIDED_COPY),
        terminal=_terminal_block(),
    )
    payload.update(overrides)
    return payload


def _rendered_payload(**overrides) -> dict:
    """The second surface's conforming record, for the cross-surface matrix below."""
    payload = _payload(
        workspace_slug=WORKSPACE,
        surface=VisualReviewSurface.RENDERED_ASSET,
        instance_template="",
        viewports=[],
        fidelity=FidelityClaim.NOT_CLAIMED,
        reference=None,
        implementation=None,
        compared_regions=["idle contact sheet at 1x"],
    )
    payload.update(overrides)
    return payload


def _web_payload(**overrides) -> dict:
    payload = _payload(workspace_slug=WORKSPACE, instance_template=f"{WORKSPACE}/web")
    payload.update(overrides)
    return payload


def _conforming() -> dict[VisualReviewSurface, object]:
    """One conforming record builder per member, keyed by the member itself.

    A function rather than a module constant, and every other member reference
    below is inside a test body for the same reason `test_visual_qa_lane_holds`
    reaches its new symbols as `ux_answers.X`: a module that touches
    `VisualReviewSurface.TERMINAL` at import time fails to COLLECT while the
    implementation is red, which hides every other test in the file behind one
    error.

    The coverage assertions are derived from `VisualReviewSurface` itself, never
    from this table, so a fourth member fails rather than going untested.
    """
    return {
        VisualReviewSurface.WEB_PAGE: _web_payload,
        VisualReviewSurface.RENDERED_ASSET: _rendered_payload,
        VisualReviewSurface.TERMINAL: _terminal_payload,
    }


def _refused(payload: dict) -> str:
    with pytest.raises((ValidationError, ValueError)) as caught:
        VisualQaResult.model_validate(payload)
    return str(caught.value)


# ---- the tickets ---------------------------------------------------------------------


def _stages(surface: VisualReviewSurface) -> list[WorkflowStageDef]:
    return [
        WorkflowStageDef(
            key="implement", name="Implement", order=1, agent_id="backend_implementer"
        ),
        WorkflowStageDef(
            key=REVIEW,
            name="Visual review",
            order=2,
            agent_id=VISUAL_QA_AGENT_ID,
            review_surface=surface,
        ),
        WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
    ]


def _make_ticket(
    session: Session, repo_path: str, surface: VisualReviewSurface, slug: str = WORKSPACE
) -> Ticket:
    """A ticket parked on a visual-review stage declaring ``surface``.

    The workspace DECLARES a launchable instance template and the capture
    runner, as loregarden does (`server`, `client`, and `scripts.visual-qa`).
    That is load-bearing for AC1: with either half missing a non-capture is
    already an environment fault, and every assertion about the fall-through
    would pass for the wrong reason.
    """
    declared = Path(repo_path) / ".loregarden"
    declared.mkdir(exist_ok=True)
    (declared / "instances.yaml").write_text(
        textwrap.dedent(
            """
            version: 1
            templates:
              - name: web
                kind: server
                command: ["python3", "-m", "http.server", "{port}"]
            """
        ),
        encoding="utf-8",
    )
    client = Path(repo_path) / "client"
    (client / "scripts").mkdir(parents=True, exist_ok=True)
    (client / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "node scripts/visual-qa.mjs"}}),
        encoding="utf-8",
    )
    (client / "scripts" / "visual-qa.mjs").write_text(
        "console.log('visual-qa')\n", encoding="utf-8"
    )
    stages = _stages(surface)
    template = WorkflowTemplate(
        slug=f"vq-terminal-{uuid4()}",
        name="CLI change",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in stages]),
        transitions_json=json.dumps(
            [
                {"from": "implement", "to": REVIEW, "when": "pass"},
                {"from": REVIEW, "to": "done", "when": "pass"},
            ]
        ),
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=slug,
        name="CLI works",
        repo_path=repo_path,
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    ticket = Ticket(
        external_id=f"cli-vq-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="Read tickets without creating a worktree",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=REVIEW,
        workflow_stage_status=StageStatus.RUNNING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=REVIEW,
            stages_json=initial_stages_json(stages),
        )
    )
    session.commit()
    return ticket


@pytest.fixture(name="terminal_ticket")
def terminal_ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    return _make_ticket(db_session, str(tmp_path), VisualReviewSurface.TERMINAL)


@pytest.fixture(name="web_ticket")
def web_ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    return _make_ticket(db_session, str(tmp_path), VisualReviewSurface.WEB_PAGE)


def _record(session: Session, ticket: Ticket, payload: dict) -> str:
    payload = dict(payload, ticket_id=ticket.external_id)
    store_captures(ticket.id, *capture_ids_cited(payload))
    return execute_tool(session, RECORD_TOOL, payload)


def _record_not_captured(session: Session, ticket: Ticket, missing: list[str]) -> str:
    return _record(
        session,
        ticket,
        {
            "workspace_slug": WORKSPACE,
            "outcome": VisualQaOutcome.NOT_CAPTURED,
            "console_errors": [],
            "not_captured": {"workspace_slug": WORKSPACE, "missing": missing},
        },
    )


def _held(session: Session, ticket: Ticket) -> str:
    return missing_visual_qa_result(session, ticket, agent_id=VISUAL_QA_AGENT_ID)


#: A design output that decides a TERMINAL surface, as lg-carry-product-825's
#: does: an empty `no_change_reason`, so `_no_user_facing_surface` does not
#: excuse the lane and the ticket owes a review. `primary_target` is a server
#: file because the surface IS the CLI.
_TERMINAL_DESIGN = {
    "question": "Why was the ticket read refused, and what does the operator do next?",
    "action": "Read the refusal on stderr and re-run from a checkout",
    "real_data": "exit 2, 0 bytes on stdout, one 923-byte line on stderr over 87 guard tests",
    "primary_target": "server/loregarden/cli/mcp_tools.py",
    "related_targets": [],
    "mode": "operate",
    "signature_move": ["the refusal that names the three commands"],
    "standard_components": ["the CLI's own refusal writer"],
    "global_system_effect": "scoped_adaptation",
    "global_system_note": (
        "Approved by the operator on 2026-12-18 against revision 1; reaches the CLI only."
    ),
}

_BUILT = {
    "recorded_from": "server/loregarden/cli/mcp_tools.py",
    "measured_values": [{"name": "refusal copy", "value": "916 characters"}],
    "disposition": "ship",
    "requested_fixes": [],
    "standard_components_only": True,
    "non_standard_found": [],
}


def _record_a_terminal_design(session: Session, ticket: Ticket) -> None:
    execute_tool(
        session,
        "loregarden_record_ux_answers",
        {"ticket_id": ticket.external_id, **_TERMINAL_DESIGN},
    )


def _amend(session: Session, ticket: Ticket) -> None:
    ux_answers.amend_with_built_surface(
        session, ticket, ux_answers.BuiltSurface.model_validate(_BUILT)
    )


# =====================================================================================
# AC2 — a terminal surface has a conforming record
# =====================================================================================


def test_a_conforming_terminal_record_validates_with_no_instance_viewport_or_capture_id():
    """The one test the whole change stands on, and risk 1 of the spec.

    `_check_evidence` demanded a capture_id of EVERY captured record. Left
    alone, it refuses this record for a screenshot nobody can take — the
    ticket's own trap, rebuilt one layer down, with every other test of the new
    shape still passing.
    """
    result = VisualQaResult.model_validate(_terminal_payload())

    assert result.surface is VisualReviewSurface.TERMINAL
    assert result.instance_template == ""
    assert result.viewports == []
    assert result.evidence_capture_ids == []
    assert result.reference is None and result.implementation is None
    assert result.terminal.command == COMMAND
    assert result.terminal.exit_code == EXIT_CODE
    assert result.terminal.stdout_bytes == STDOUT_BYTES
    assert result.terminal.stderr_bytes == STDERR_BYTES


def test_a_zero_exit_code_and_zero_bytes_on_every_stream_are_answers_not_absences():
    """Risk 3. A falsy check reads `exit_code=0` and `stdout_bytes=0` as absent
    and refuses lg-carry-product-825's true record, whose stdout IS 0 bytes.

    Both zeros at once, because a check written as `if not (exit_code and
    stdout_bytes)` survives either one alone.
    """
    result = VisualQaResult.model_validate(
        _terminal_payload(terminal=_terminal_block(exit_code=0, stdout_bytes=0, stderr_bytes=0))
    )

    assert result.terminal.exit_code == 0
    assert result.terminal.stdout_bytes == 0
    assert result.terminal.stderr_bytes == 0


@pytest.mark.parametrize(
    ("absent", "named"),
    [
        ("command", "command"),
        ("exit_code", "exit_code"),
        ("stdout_bytes", "stdout"),
        ("stderr_bytes", "stderr"),
    ],
)
def test_a_terminal_block_missing_any_one_field_is_refused(absent: str, named: str):
    """Each field required with NO default: a defaulted `exit_code` would report
    an exit nobody examined as a success."""
    block = _terminal_block()
    block.pop(absent)

    message = _refused(_terminal_payload(terminal=block))

    assert named in message, message


def test_a_terminal_record_with_no_terminal_block_at_all_is_refused():
    payload = _terminal_payload()
    payload.pop("terminal")

    message = _refused(payload)

    assert "terminal block" in message, message


def test_a_terminal_record_naming_an_empty_command_is_refused():
    """A blank is the shape a form gets filled with, and has the length every
    `is not None` guard asks for."""
    message = _refused(_terminal_payload(terminal=_terminal_block(command="   ")))

    assert "command" in message, message


@pytest.mark.parametrize("stream", ["stdout_bytes", "stderr_bytes"])
def test_a_negative_byte_count_is_refused(stream: str):
    """The boundary below zero. No stream wrote minus one byte, so a record
    claiming it was not measured — it was invented."""
    message = _refused(_terminal_payload(terminal=_terminal_block(**{stream: -1})))

    assert stream.split("_")[0] in message, message


def test_a_terminal_record_naming_an_instance_is_refused():
    """A browser field on a terminal record is a claim about an instance nobody
    launched, so it is refused rather than ignored."""
    message = _refused(_terminal_payload(instance_template=f"{WORKSPACE}/web"))

    assert f"{WORKSPACE}/web" in message, message
    assert "no instance runs" in message, message


def test_a_terminal_record_carrying_viewports_is_refused():
    message = _refused(
        _terminal_payload(
            viewports=[{"label": "desktop", "width_css_px": 1440, "height_css_px": 900}]
        )
    )

    assert "viewport" in message, message


@pytest.mark.parametrize("side", ["reference", "implementation"])
def test_a_terminal_record_carrying_a_measured_capture_is_refused(side: str):
    """No device pixels exist for a stream of bytes (spec assumption A2)."""
    message = _refused(_terminal_payload(**{side: _capture("c" * 32 + ".png")}))

    assert side in message, message


def test_a_terminal_record_claiming_fidelity_is_refused():
    message = _refused(_terminal_payload(fidelity=FidelityClaim.BOUNDED_REGIONS))

    assert "fidelity" in message, message


def test_a_terminal_record_citing_a_filesystem_path_as_evidence_is_still_refused():
    """D3's second half. A terminal record owes no capture_id; that is not
    licence to send a path, which would put the bytes on one machine."""
    message = _refused(_terminal_payload(evidence_capture_ids=[".visual-qa/refusal.png"]))

    assert "path" in message, message


@pytest.mark.parametrize(
    ("field", "named"),
    [
        ("severities", "severity"),
        ("baseline", "baseline"),
        ("decided_copy_compared", "decided_copy_compared"),
    ],
)
def test_a_terminal_record_still_owes_every_rule_that_is_not_about_a_browser(
    field: str, named: str
):
    """The browser rules stand aside; nothing else does. The copy rule matters
    most here: on this surface the copy is the only thing there is to look at."""
    empty = None if field == "baseline" else []

    message = _refused(_terminal_payload(**{field: empty}))

    assert named in message, message


def test_a_terminal_record_omitting_console_errors_is_refused():
    """Absent and empty are different claims, and the field has no default."""
    payload = _terminal_payload()
    payload.pop("console_errors")

    message = _refused(payload)

    assert "console_errors" in message, message


def test_console_errors_present_and_empty_is_the_clean_answer_on_a_terminal():
    assert VisualQaResult.model_validate(_terminal_payload(console_errors=[])).console_errors == []


@pytest.mark.parametrize(
    "surface", [VisualReviewSurface.WEB_PAGE, VisualReviewSurface.RENDERED_ASSET]
)
def test_a_terminal_block_on_a_record_of_another_surface_is_refused(
    surface: VisualReviewSurface,
):
    """The stray-block refusal `_check_non_capture` already makes for
    `not_captured`: a block belonging to another surface is not ignored."""
    payload = _conforming()[surface](terminal=_terminal_block())

    message = _refused(payload)

    assert "terminal" in message, message


def test_a_rendered_asset_record_with_no_capture_id_is_still_refused():
    """Kills the mutant that stands `_check_evidence` aside for every surface
    that drives no instance, instead of for the terminal alone.

    `drives_an_instance` is the right question for the two HOLD predicates and
    the wrong one here: a rendered asset launches nothing and its evidence is
    still pixels somebody else must be able to open, while a terminal's evidence
    is the block. One predicate answering both questions quietly drops the only
    rule tying an image review to the images, and every other test in this file
    and the rendered-asset file still passes.
    """
    message = _refused(_rendered_payload(evidence_capture_ids=[]))

    assert "evidence" in message or "capture_id" in message, message


def test_the_recording_tool_itself_accepts_and_stores_a_terminal_record(
    db_session: Session, terminal_ticket: Ticket
):
    """Through the real MCP tool and read back out of the artifact store, not
    just through the model.

    The tool's arguments come from the record model, and the record is validated
    on write — but "the model accepts it" and "the tool a lane actually calls
    accepts it" are different claims, and the second is the one a lane meets.
    """
    _record(db_session, terminal_ticket, _terminal_payload())

    stored = latest_visual_qa_result(db_session, terminal_ticket)
    assert stored is not None
    assert stored.surface is VisualReviewSurface.TERMINAL
    assert stored.terminal is not None
    assert stored.terminal.stderr_bytes == STDERR_BYTES


# =====================================================================================
# AC3 — a surface mismatch is still held, in both directions
# =====================================================================================


def test_a_terminal_record_on_a_web_page_stage_is_held(db_session: Session, web_ticket: Ticket):
    """A lane cannot declare its own way out of the browser by naming the new
    surface: the template decides what this lane looks at."""
    _record(db_session, web_ticket, _terminal_payload())

    detail = _held(db_session, web_ticket)

    assert VisualReviewSurface.TERMINAL.value in detail, detail
    assert VisualReviewSurface.WEB_PAGE.value in detail, detail
    assert _lane_status(db_session, web_ticket) is StageReportStatus.NEEDS_REWORK


def test_a_web_page_record_on_a_terminal_stage_is_held(
    db_session: Session, terminal_ticket: Ticket
):
    """The other direction: adding a shape must not loosen the existing check."""
    _record(db_session, terminal_ticket, _web_payload())

    detail = _held(db_session, terminal_ticket)

    assert VisualReviewSurface.WEB_PAGE.value in detail, detail
    assert VisualReviewSurface.TERMINAL.value in detail, detail
    assert _lane_status(db_session, terminal_ticket) is StageReportStatus.NEEDS_REWORK


# =====================================================================================
# AC1 — the trap and its exit, as one pair. NOT an xfail.
# =====================================================================================


def test_a_terminal_design_on_a_web_page_stage_is_still_held_and_is_not_an_environment_fault(
    db_session: Session, web_ticket: Ticket
):
    """The first half of AC1, and it STAYS TRUE after the fix.

    A ticket whose design decides a terminal, on a stage declaring `web_page`,
    in a workspace that declares an instance template, whose design output
    carries an empty `no_change_reason`: its honest `not_captured` still reads
    as the lane's own hold. `workspace_declarations` reports nothing missing,
    `_launch_refused` finds no refusal record for a launch nobody attempted, and
    the fault is "".

    This is deliberately NOT written as an xfail expecting a flip. The exit from
    this state is the STAGE'S DECLARATION, carried by lg-carry-product-3419 —
    not a loosened environment fault, which would release a review stage with
    nobody having looked. An xfail here would never XPASS and would read as an
    unfixed defect forever.
    """
    _record_a_terminal_design(db_session, web_ticket)
    _record_not_captured(db_session, web_ticket, [".loregarden/instances.yaml"])

    assert visual_qa_environment_fault(db_session, web_ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    detail = _held(db_session, web_ticket)
    assert detail, "an honest non-capture on a web_page stage is still the lane's hold"
    assert _lane_status(db_session, web_ticket) is StageReportStatus.NEEDS_REWORK


def test_the_same_ticket_on_a_stage_declaring_terminal_is_released_by_a_conforming_record(
    db_session: Session, terminal_ticket: Ticket
):
    """The second half: the exit is the declaration, and it needs no false record.

    Same workspace, same design output with an empty `no_change_reason` — only
    the stage's declared surface differs. A record carrying the command, the
    exit code and each stream's byte count releases the stage.
    """
    _record_a_terminal_design(db_session, terminal_ticket)
    _record(db_session, terminal_ticket, _terminal_payload())
    _amend(db_session, terminal_ticket)

    assert _held(db_session, terminal_ticket) == ""
    assert _lane_status(db_session, terminal_ticket) is StageReportStatus.PASS


def test_a_terminal_review_reporting_findings_is_a_recorded_verdict_not_a_hold(
    db_session: Session, terminal_ticket: Ticket
):
    """A reject must be recordable, or the refusal copy it rejects is never sent
    back — the same half that `rendered_asset` was added for."""
    _record_a_terminal_design(db_session, terminal_ticket)
    _record(
        db_session,
        terminal_ticket,
        _terminal_payload(
            outcome=VisualQaOutcome.FINDINGS,
            severities=[
                {"severity": "p0", "count": 1},
                {"severity": "p1", "none_found": True},
                {"severity": "p2", "none_found": True},
            ],
        ),
    )
    _amend(db_session, terminal_ticket)

    assert _held(db_session, terminal_ticket) == ""


def test_a_non_capture_on_a_terminal_stage_is_the_lanes_own_hold(
    db_session: Session, terminal_ticket: Ticket
):
    """Nothing is launched to review a terminal, so no missing declaration can
    be why nothing was looked at. The hold is a rework round that tells the lane
    how to record a terminal review — not a green, and not a person's block."""
    _record_not_captured(db_session, terminal_ticket, [".loregarden/instances.yaml"])

    assert (
        visual_qa_environment_fault(db_session, terminal_ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    )
    detail = _held(db_session, terminal_ticket)
    assert f"surface={VisualReviewSurface.TERMINAL.value}" in detail, detail
    assert _lane_status(db_session, terminal_ticket) is StageReportStatus.NEEDS_REWORK


# =====================================================================================
# AC6 — the words, D1-D4, verbatim
# =====================================================================================


def _terminal_hold(problem: str) -> str:
    """D1's sentence, assembled with the same pieces the module interpolates."""
    return (
        f"{problem}, and this lane cannot pass without one: a claimed pass with no conforming "
        "record is a surface nobody looked at. This stage reviews a terminal, so no instance "
        f"is launched and nothing is opened in a browser. Call `{RECORD_TOOL}` with surface="
        f"{VisualReviewSurface.TERMINAL.value}, no instance_template and no viewports, a "
        "terminal block naming the command run, its exit code and the byte count on stdout and "
        "on stderr, the literal copy compared against the design output's decided text in "
        "decided_copy_compared, a count or an explicit none at each severity, the baseline and "
        "console_errors (send []) — no capture_ids are owed, because the command, the exit "
        "code and the byte counts are the evidence a terminal has — then report pass again."
    )


def test_a_terminal_stage_with_no_record_gets_the_terminal_hold_verbatim(
    db_session: Session, terminal_ticket: Ticket
):
    """D1, asserted as a whole string rather than by keyword.

    A keyword assertion (`"terminal" in detail`) passes against a hold that
    names the surface and then asks for viewports anyway, which is this
    ticket's defect restated as copy.
    """
    detail = _held(db_session, terminal_ticket)

    assert detail == _terminal_hold(
        f"No visual QA result is recorded for {terminal_ticket.external_id}"
    ), detail


def test_the_terminal_hold_never_asks_for_a_browser_field(
    db_session: Session, terminal_ticket: Ticket
):
    """The browser hold's own instruction, asserted ABSENT. A third branch, not
    a widened else: a terminal stage falling through to the browser instruction
    is what this ticket is about."""
    detail = _held(db_session, terminal_ticket)

    assert "both captures' dimensions and densities" not in detail, detail
    assert "capture_ids of the screenshots" not in detail, detail
    assert "outcome=not_captured" not in detail, detail


@pytest.mark.parametrize(
    ("break_it", "expected"),
    [
        pytest.param(
            {"instance_template": f"{WORKSPACE}/web"},
            (
                f"a terminal record names instance template '{WORKSPACE}/web': no instance runs "
                "for a terminal, so send instance_template empty"
            ),
            id="instance_template_present",
        ),
        pytest.param(
            {"viewports": [{"label": "desktop", "width_css_px": 1440, "height_css_px": 900}]},
            (
                "a terminal record carries viewports: a stream of bytes has no viewport, so "
                "send none and state the command, its exit code and the byte count on each "
                "stream in the terminal block"
            ),
            id="viewports_present",
        ),
        pytest.param(
            {"terminal": None},
            (
                "a terminal record must carry a terminal block: the command run, its exit code, "
                "and the byte count on stdout and on stderr are the evidence a terminal has, "
                "and a verdict without them is a claim about bytes nobody counted"
            ),
            id="terminal_block_absent",
        ),
        pytest.param(
            {"terminal": _terminal_block(command="")},
            (
                "a terminal record must name the command it ran: a verdict on a terminal "
                "nobody can re-run is unreviewable"
            ),
            id="command_absent",
        ),
        pytest.param(
            {"decided_copy_compared": []},
            (
                "a terminal record must name the literal copy it compared against the design "
                "output's decided text in decided_copy_compared: a refusal message is copy, and "
                "on this surface the copy is the only thing there is to look at"
            ),
            id="decided_copy_absent",
        ),
    ],
)
def test_each_terminal_refusal_is_the_decided_sentence(break_it: dict, expected: str):
    """D2. Each refusal names the field AND why the field cannot exist here, in
    `_check_rendered_asset`'s voice — because ignoring a browser field lets a
    lane claim a browser nobody drove."""
    message = _refused(_terminal_payload(**break_it))

    assert expected in message, message


def test_the_byte_count_refusal_says_a_zero_is_an_answer():
    """D2's `byte_counts_absent`, spelled out separately because 0 is the honest
    answer on lg-carry-product-825's stdout: a lane reading this must not
    "fix" its record by inventing a count.

    The fields are required with no default, so pydantic's own "Field required"
    fires before any after-validator: carrying this sentence means checking
    presence in a `mode="before"` validator on the block. That is the point —
    the generic error names the field and says nothing about zero, which is the
    one thing a lane whose stdout really was empty needs to be told.
    """
    block = _terminal_block()
    block.pop("stdout_bytes")

    message = _refused(_terminal_payload(terminal=block))

    assert (
        "a terminal record states the byte count on stdout and on stderr, zero included: "
        "absent and zero are different claims, and zero bytes on a stream is a finding about "
        "the stream rather than a missing field"
    ) in message, message


def _unnamed_surfaces(text: str) -> list[str]:
    """The members ``text`` does not name, in any of the spellings prose uses.

    `WEB_PAGE`, `web_page` and "web-page" are the same claim about the same
    member, and which one a comment uses is the author's business. What AC6
    asks is that no member is left out, so this reports omissions rather than
    dictating a spelling.
    """
    lowered = text.lower()
    return [
        member.name
        for member in VisualReviewSurface
        if not any(
            spelling in lowered
            for spelling in (
                member.name.lower(),
                member.value,
                member.value.replace("_", " "),
                member.value.replace("_", "-"),
            )
        )
    ]


def _enum_comment(member: VisualReviewSurface) -> str:
    """The `#:` block immediately above ``member``'s assignment in the enum module."""
    lines = inspect.getsource(review_surface_enums).splitlines()
    index = next(i for i, line in enumerate(lines) if re.match(rf"\s*{member.name}\s*=", line))
    comment: list[str] = []
    for line in reversed(lines[:index]):
        if not line.strip().startswith("#:"):
            break
        comment.insert(0, line.strip().removeprefix("#:").strip())
    return " ".join(comment)


def test_every_surface_member_is_taught_at_the_enum_itself():
    """D4's first site. A member added to the enum with no comment leaves the
    next reader guessing which of three branches it takes."""
    for member in VisualReviewSurface:
        assert _enum_comment(member), f"{member.name} has no `#:` comment"


def test_the_enum_comment_for_the_terminal_names_its_own_evidence():
    comment = _enum_comment(VisualReviewSurface.TERMINAL)

    assert "exit code" in comment, comment
    assert "stdout" in comment and "stderr" in comment, comment
    assert "decided text" in comment or "decided copy" in comment, comment


def test_the_recording_tools_advertised_schema_names_all_three_surfaces():
    """`use_attribute_docstrings` makes pydantic read the SOURCE LITERAL of the
    `surface` attribute docstring, so that literal IS what the recording tool
    advertises. Interpolating a constant there empties the description — which
    is strictly worse than a stale sentence, and passes an
    "equals the constant" assertion because empty equals empty. Hence the
    non-empty assertion first.
    """
    description = VisualQaResult.model_fields["surface"].description

    assert description, "the surface field advertises nothing: a constant was interpolated"
    for member in VisualReviewSurface:
        assert member.value in description, f"{member.value} is not advertised: {description}"


def test_the_tool_description_names_all_three_surfaces():
    (definition,) = VISUAL_QA_TOOL_DEFINITIONS
    description = definition["description"]

    assert _unnamed_surfaces(description) == [], description


def test_both_review_surface_comments_in_schemas_name_all_three_members():
    """schemas.py:158 and :1188. A `#:` comment cannot interpolate a constant,
    so these are the two sites that can only drift."""
    lines = Path(inspect.getfile(schemas)).read_text(encoding="utf-8").splitlines()
    declarations = [
        index for index, line in enumerate(lines) if line.strip().startswith("review_surface:")
    ]

    assert len(declarations) == 2, declarations
    for index in declarations:
        comment: list[str] = []
        for line in reversed(lines[:index]):
            if not line.strip().startswith("#:"):
                break
            comment.insert(0, line.strip().removeprefix("#:").strip())
        block = " ".join(comment)
        unnamed = _unnamed_surfaces(block)
        assert unnamed == [], f"{unnamed} unnamed at schemas.py:{index + 1}: {block}"


# =====================================================================================
# AC7 — the class, not the instance: walk the enum, not a list of three
# =====================================================================================


def _drives_an_instance() -> dict[VisualReviewSurface, bool]:
    """The decided answer to "does this surface drive an instance?", per member.

    Only `web_page` launches anything. The coverage assertion is taken from
    `VisualReviewSurface` itself, so a fourth member fails here instead of
    inheriting the browser path.
    """
    return {
        VisualReviewSurface.WEB_PAGE: True,
        VisualReviewSurface.RENDERED_ASSET: False,
        VisualReviewSurface.TERMINAL: False,
    }


def test_every_surface_has_a_decided_answer_to_whether_it_drives_an_instance():
    """AC7's own criterion. Two predicates asked this question by comparing
    against one named member (`is RENDERED_ASSET`), which exempts every member
    nobody enumerated — and the exempted member gets a hold with no honest way
    out, which is this ticket."""
    decided = _drives_an_instance()
    assert set(decided) == set(VisualReviewSurface)

    for member, expected in decided.items():
        assert member.drives_an_instance is expected, member.name


@pytest.mark.parametrize("function_name", ["_surface_fault", "visual_qa_environment_fault"])
def test_the_hold_predicates_ask_the_enum_rather_than_naming_one_member(function_name: str):
    """The question is asked ONCE, on the vocabulary itself.

    A per-site `is RENDERED_ASSET` comparison is what let the terminal fall into
    the browser branch; leaving one in place ships this change with the trap
    still there at a different line. `_check_rendered_asset` and the per-surface
    hold sentences legitimately name the member — these two predicates do not.
    """
    source = inspect.getsource(getattr(visual_qa_result_module, function_name))

    assert VisualReviewSurface.RENDERED_ASSET.name not in source, source
    assert "drives_an_instance" in source, source


def test_every_surface_has_a_record_validator_branch_written_for_it():
    """Each member's conforming record validates, and is refused under every
    OTHER member — which is only true if each has its own branch.

    A member that fell into another's branch would either refuse its own
    conforming record or accept a foreign one.
    """
    conforming = _conforming()
    assert set(conforming) == set(VisualReviewSurface)

    for member, build in conforming.items():
        assert VisualQaResult.model_validate(build()).surface is member
        for other in VisualReviewSurface:
            if other is member:
                continue
            assert _refused(build(surface=other)), f"{other.name} accepted {member.name}'s record"


def test_every_surface_gets_its_own_hold_sentence(db_session: Session, tmp_path):
    """`_hold` chose the browser instruction for everything that was not
    `RENDERED_ASSET`. A fourth member added later must fail this test rather
    than being told to send viewports for a surface that has none."""
    holds = {}
    for index, member in enumerate(VisualReviewSurface):
        repo = tmp_path / f"repo-{index}"
        repo.mkdir()
        slug = f"{WORKSPACE}-{index}"
        ticket = _make_ticket(db_session, str(repo), member, slug=slug)
        detail = _held(db_session, ticket)
        assert detail, f"{member.name} holds nothing when no record exists"
        holds[member] = detail.replace(ticket.external_id, "<ticket>").replace(slug, "<workspace>")

    assert len(set(holds.values())) == len(holds), holds
