"""AC3-AC8: the refusal to run the component check reaches the ticket's record.

lg-carry-product-3361. `look_up_blocks` tells four outcomes apart and writes the
reason it could not look (897's C7, asserted in `test_block_catalog_query.py`);
`ux_answers._catalog_undecided` then dropped that reason on the floor. So on any
machine or CI job without the `lore-eden` workspace row, a `ui-design` stage
passed a component check that examined ZERO blocks, and nothing anywhere said
so: examined-and-found-nothing and examined-nothing were indistinguishable from
outside AND from inside.

Two things are asserted here, and the second is as load-bearing as the first:

1. the written reason reaches the ticket's record as a notice row (AC3, AC5-AC8), and
2. the stage still PASSES (AC4). An unreadable library is not evidence that a
   component is missing, and holding here would send ui-design back to rename a
   component that exists — 897's settled G2 decision, and this ticket's own
   defect reproduced one layer up.

`lore-eden` IS registered on this machine with a real `ts/` tree, so zero
notices would be filed here today: every test below drives the unreadable state
deliberately (a `db_session` with no such row, or a `repo_path` that is a file),
never by looking at a screen. `test_block_catalog_decision_record.py` must stay
out of this branch's `git diff --stat` (AC9), which is why these tests are a new
file rather than an addition to it.

Every ux_answers fixture is written through the real `loregarden_record_ux_answers`
operation. A hand-built `Artifact` row bypasses the writer's own read and passes
under the defect.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from block_catalog_fixtures import STANDARD_MODULES, kit_subdir, write_kit
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import AgentRun, Artifact, ArtifactKind, Ticket, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.services.artifact_records import is_system_record
from loregarden.services.block_catalog_lookup import LIBRARY_WORKSPACE_SLUG, look_up_blocks
from loregarden.services.stages import stage_verdict
from loregarden.services.ux_answers import missing_ux_answers
from sqlmodel import Session, select
from tests.factories import make_agent_run, make_ticket, make_workspace

#: The kind as it is stored, read as the literal string every test but AC5's own
#: asserts on. `artifacts.kind` is `str`, so the row carries this whatever the
#: enum is named; AC5's test is the one that pins the enum member to it.
NOTICE_KIND = "component_set_not_checked"

#: D5, verbatim. Em dash, not a hyphen.
NOTICE_TITLE = "Component set not checked — the shared block library could not be read"

#: D6: the body's key set, EXACTLY. Asserted as set equality so a sixth key
#: fails, and so `status` — which `reportVerdict` (client/src/lib/ticketTimeline.ts:163-167)
#: turns into a VerdictPill on a stage that passed — can never be one of them.
BODY_KEYS = {"note", "reason", "stage_key", "held", "leg"}

#: The stage whose pass the notice is about, and the leg `look_up_blocks`
#: reports the library's store state on (`LIBRARY_LEG`).
UI_DESIGN_STAGE_KEY = "ui-design"
LIBRARY_LEG = "library"

FIVE_STATES = ("loading", "empty", "error", "in_flight", "keyboard")


def _ui_output(**overrides) -> dict:
    """A complete `operate` design output: every check satisfied but the catalog.

    Deliberately complete, because the thing under test is what happens when the
    ONLY outstanding issue is a library nobody could open. A fixture missing
    anything else would hold the stage for that instead, and AC4's assertion
    would pass for the wrong reason.
    """
    payload = {
        "question": "Which review lanes have looked at this ticket in a browser?",
        "action": "Open the visual lane's captures from the review row",
        "real_data": "4 lanes over 204 recorded visual_qa runs on the sandbox snapshot",
        "primary_target": "client/src/pages/Review.tsx",
        "related_targets": ["client/src/components/review/LaneRow.tsx"],
        "mode": "operate",
        "signature_move": ["the lane strip's severity gradient down the left gutter"],
        "standard_components": ["Button", "Select", "ModalShell"],
        "global_system_effect": "scoped_adaptation",
        "global_system_note": (
            "Approved by the product owner against revision 11; reaches the review page "
            "only, and the gutter gradient is an intentional local override of the card "
            "border token."
        ),
        "state_copy": [
            {
                "state": state,
                "copy": f"Waiting for permission… ({state})",
                "live_controls": ["Cancel"],
            }
            for state in FIVE_STATES
        ],
        "error_state": {
            "draft_survives": True,
            "retry_offered": True,
            "dismissible": True,
            "recovery_destination": "the Instances page for this workspace",
        },
    }
    payload.update(overrides)
    return payload


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    workspace = make_workspace(db_session, slug="component-notice")
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-component-notice-1",
        title="Review page: show each lane's captures",
    )


def _record(session: Session, ticket: Ticket, **payload) -> None:
    execute_tool(
        session, "loregarden_record_ux_answers", {"ticket_id": ticket.external_id, **payload}
    )


def _derive(session: Session, ticket: Ticket, *, agent_id: str = UI_DESIGN_AGENT_ID) -> str:
    """One pass-time check of this ticket, exactly as the verdict runs it."""
    return missing_ux_answers(session, ticket, agent_id=agent_id)


def _notices(session: Session, ticket: Ticket) -> list[Artifact]:
    return list(
        session.exec(
            select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == NOTICE_KIND)
        ).all()
    )


def _body(artifact: Artifact) -> dict:
    return json.loads(artifact.content_json)


def _the_notice(session: Session, ticket: Ticket) -> Artifact:
    rows = _notices(session, ticket)
    assert len(rows) == 1, f"expected exactly one notice row, found {len(rows)}"
    return rows[0]


def _unreadable_reason(session: Session) -> str:
    """What `look_up_blocks` says about the library in THIS session, live.

    Read from the real query rather than written out here: the whole point of
    AC3 is that the reason the module produced is the reason the row carries, so
    a literal copy in this file would pass against a writer that produced its
    own sentence.
    """
    reason = look_up_blocks(session)["reason"]
    assert reason, "the fixture is not in a could-not-look state, so there is no reason to carry"
    return reason


def _register_readable_library(session: Session, root) -> None:
    """Register `lore-eden` at a kit the generator can actually read."""
    subdir = kit_subdir()
    kit = root / subdir if subdir else root
    kit.mkdir(parents=True, exist_ok=True)
    write_kit(kit, modules=STANDARD_MODULES)
    session.add(Workspace(slug=LIBRARY_WORKSPACE_SLUG, name="lore-eden", repo_path=str(root)))
    session.commit()


def _ui_design_run(session: Session, ticket: Ticket, *, run_code: str, created_at=None) -> AgentRun:
    run = make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=run_code,
        agent_id=UI_DESIGN_AGENT_ID,
        stage_key=UI_DESIGN_STAGE_KEY,
    )
    if created_at is not None:
        run.created_at = created_at
        session.add(run)
        session.commit()
        session.refresh(run)
    return run


# ---- AC3: the reason reaches the stored row ------------------------------------------


def test_a_pass_against_an_unreadable_library_files_a_notice_carrying_the_reason_verbatim(
    db_session: Session, ticket: Ticket
):
    """AC3. `db_session` has no `lore-eden` row, which is CI and a fresh checkout.

    The assertion is equality against the live reply's own `reason`, not a
    substring and not a copy of the sentence: `reply["reason"]` is what names
    which of the three fixes the operator owes, and a reworded, prefixed or
    truncated body is the distinction 897 built thrown away a second time.
    """
    _record(db_session, ticket, **_ui_output())
    expected = _unreadable_reason(db_session)

    _derive(db_session, ticket)

    assert _body(_the_notice(db_session, ticket))["reason"] == expected


def test_the_reason_is_threaded_from_the_arm_that_failed_and_not_a_constant(
    db_session: Session, ticket: Ticket, tmp_path
):
    """AC3's mutation: a writer that files one hard-coded sentence.

    This drives a DIFFERENT arm — the row is registered and its `repo_path` is a
    file — whose reason names the path rather than the registration. A constant
    body, or one built from the kind's own title, passes the test above and
    fails this one. The two arms name different fixes; that is the whole of C7.
    """
    not_a_directory = tmp_path / "lore-eden-is-a-file"
    not_a_directory.write_text("", encoding="utf-8")
    db_session.add(
        Workspace(slug=LIBRARY_WORKSPACE_SLUG, name="lore-eden", repo_path=str(not_a_directory))
    )
    db_session.commit()
    _record(db_session, ticket, **_ui_output())
    expected = _unreadable_reason(db_session)

    _derive(db_session, ticket)

    stored = _body(_the_notice(db_session, ticket))["reason"]
    assert stored == expected
    assert str(not_a_directory) in stored, (
        "the stored reason does not name the path the operator has to fix, so it is not "
        "this arm's reason"
    )


def test_a_readable_library_files_no_notice_at_all(db_session: Session, ticket: Ticket, tmp_path):
    """AC3's boundary, and the mutation every test above invites.

    KILLS: a writer called unconditionally from the component check. A notice
    filed on every pass is a notice nobody reads, and it would claim a check
    that DID run examined nothing — the same lie pointing the other way.
    """
    _register_readable_library(db_session, tmp_path / "lore-eden")
    _record(db_session, ticket, **_ui_output())
    assert look_up_blocks(db_session)["reason"] == "", "the fixture library was not read"

    assert _derive(db_session, ticket) == "", "the readable-library fixture holds the stage"
    assert _notices(db_session, ticket) == []


# ---- AC4 / AC9: the stage is still not held -------------------------------------------


def test_an_unreadable_library_does_not_hold_the_stage(db_session: Session, ticket: Ticket):
    """AC4, and 897's settled G2 decision.

    An agent cannot fix a library it cannot see, so an unreadable one must never
    send ui-design back to rename a component that exists. Asserted POSITIVELY —
    `""`, not "no mention of the catalog" — because a hold with a different
    reason is still a hold.
    """
    _record(db_session, ticket, **_ui_output())

    assert _derive(db_session, ticket) == ""


def test_the_folded_signal_list_carries_no_ux_answers_entry(db_session: Session, ticket: Ticket):
    """AC4 at the layer the verdict actually reads.

    `missing_ux_answers` returning `""` is the claim; this is the claim where it
    lands. KILLS: a notice filed as a NEEDS_REWORK `VerdictSignal` whose detail
    carries the reason — which would hold the stage while every test above still
    passed.
    """
    _record(db_session, ticket, **_ui_output())

    signals = stage_verdict._folded_pass_held_signals(
        db_session, ticket, UI_DESIGN_AGENT_ID, stage_key=UI_DESIGN_STAGE_KEY
    )

    assert [signal for signal in signals if signal.source == "ux_answers"] == []
    assert _notices(db_session, ticket), (
        "the notice was not filed on the path the verdict actually takes, so the "
        "assertion above proves only that nothing happened"
    )


# ---- AC5: D3, D4 and D9 — the kind -----------------------------------------------------


def test_d3_the_notice_has_its_own_artifact_kind_and_is_not_filed_as_error(
    db_session: Session, ticket: Ticket
):
    """D3. `isErrorOutput` is `item.kind === "error"` (ticketTimeline.ts:73-75):
    filed as `error` the row paints the Kind tag red and joins the Timeline's
    `errorCount`, so a PASSING stage would show an error. That is exactly what
    `handoff_not_validated` was moved out of `error` in 2026-10 to undo.
    """
    member = getattr(ArtifactKind, "COMPONENT_SET_NOT_CHECKED", None)
    assert member is not None, (
        "AC5/D3 adds `ArtifactKind.COMPONENT_SET_NOT_CHECKED`; a free-form title on an "
        "existing kind is not filterable and not tone-correct"
    )
    assert member.value == NOTICE_KIND

    _record(db_session, ticket, **_ui_output())
    _derive(db_session, ticket)

    assert _the_notice(db_session, ticket).kind != ArtifactKind.ERROR.value


def test_d4_the_notice_is_not_a_system_record(db_session: Session, ticket: Ticket):
    """D4. `is_system_record` matching it would hide the row behind the
    `Show N system records` checkbox — the same silence this fix exists to end,
    reproduced in the one UI it exists to reach.
    """
    _record(db_session, ticket, **_ui_output())
    _derive(db_session, ticket)
    notice = _the_notice(db_session, ticket)

    assert not is_system_record(kind=notice.kind, title=notice.title, run_code=None)


def test_d9_the_notice_kind_is_not_writer_owned(db_session: Session, ticket: Ticket):
    """D9. A kind is reserved when a consumer reads it as PROOF and a named
    writer owns producing it. This row records an ABSENCE, so an agent filing
    one claims nothing — the identical reasoning that leaves
    `handoff_not_validated` unreserved.
    """
    from loregarden.services.artifact_kind_owners import WRITER_OWNED_KINDS

    assert NOTICE_KIND not in WRITER_OWNED_KINDS


# ---- AC6: the title, verbatim ----------------------------------------------------------


def test_ac6_the_row_title_is_the_decided_string_character_for_character(
    db_session: Session, ticket: Ticket
):
    """D5, asserted as an EXACT string and not a substring.

    `.out-title-text` is `white-space: nowrap` + `text-overflow: ellipsis`
    (ArtifactPane.css:868-875), so the meaning has to sit in the first clause:
    `Component set not checked` survives the ellipsis at any column width. The
    em dash is part of the assertion — a hyphen fails.
    """
    _record(db_session, ticket, **_ui_output())
    _derive(db_session, ticket)

    assert _the_notice(db_session, ticket).title == NOTICE_TITLE


# ---- AC7: the body, and the absent `status` key -----------------------------------------


def test_ac7_the_body_keys_are_exactly_the_five_with_no_status_among_them(
    db_session: Session, ticket: Ticket
):
    """D6, as SET EQUALITY so a sixth key added later fails here rather than in
    the UI.

    `reportVerdict` (ticketTimeline.ts:163-167) returns a verdict for ANY body
    carrying both a `status` string and a `stage_key` string, which paints a
    VerdictPill on the Outputs row and a badge in the reader. A notice must not
    wear a verdict.
    """
    _record(db_session, ticket, **_ui_output())
    _derive(db_session, ticket)

    body = _body(_the_notice(db_session, ticket))

    assert set(body) == BODY_KEYS, f"the body's keys are {sorted(body)}"
    assert "status" not in body


def test_ac7_held_is_the_boolean_false_and_the_leg_and_stage_are_the_decided_values(
    db_session: Session, ticket: Ticket
):
    """D6's field rules, each one a mutation of its own.

    `held` is the BOOLEAN `False`: the string `"false"` renders as `Held: false`
    and is truthy to every reader that tests it, which is the opposite of what
    the row says. `leg` matches `LIBRARY_LEG`, so the row names which leg of the
    basis was not read.
    """
    _record(db_session, ticket, **_ui_output())
    _derive(db_session, ticket)

    body = _body(_the_notice(db_session, ticket))

    assert body["held"] is False, f"`held` is {body['held']!r}, not the boolean False"
    assert body["stage_key"] == UI_DESIGN_STAGE_KEY
    assert body["leg"] == LIBRARY_LEG
    assert body["note"].strip(), "`note` is the one sentence an operator reads first"


# ---- AC8: one row per pass, deduped on the producing run ---------------------------------


def test_ac8_two_derivations_inside_one_pass_write_exactly_one_row(
    db_session: Session, ticket: Ticket
):
    """D7. A claimed pass derives the verdict 2-3 times (orchestration_callbacks.py:656,
    run_report_settlement.py:273 and :470, parallel_stage.py:220) and
    `artifact_write.py:27` has no upsert, so the undeduped writer files one row
    per derivation. A count an operator reads as "this happened 3 times" when it
    happened once is a new lie in place of the old silence.
    """
    _ui_design_run(db_session, ticket, run_code="RUN-UI-1")
    _record(db_session, ticket, **_ui_output())

    _derive(db_session, ticket)
    _derive(db_session, ticket)
    _derive(db_session, ticket)

    assert len(_notices(db_session, ticket)) == 1


def test_ac8_the_notice_names_the_run_that_produced_it(db_session: Session, ticket: Ticket):
    """D7's key. The producing run is the newest `AgentRun` for (this ticket,
    `ui-design`, the ui-design agent) — `parallel_stage.latest_member_run`'s own
    pattern — carried as the row's `run_id`, which is what makes the dedupe
    about the PASS rather than about the ticket.
    """
    run = _ui_design_run(db_session, ticket, run_code="RUN-UI-1")
    _record(db_session, ticket, **_ui_output())

    _derive(db_session, ticket)

    assert _the_notice(db_session, ticket).run_id == run.id


def test_ac8_a_second_pass_files_its_own_notice(db_session: Session, ticket: Ticket):
    """D7's other direction, and the mutation the dedupe invites.

    KILLS: deduping on the ticket, or on the reason text. The library was
    unreadable on two separate passes and the record must say so twice — one
    arm across two passes dropped is the silence coming back for the second
    pass, which is the one somebody is looking at.
    """
    first = _ui_design_run(db_session, ticket, run_code="RUN-UI-1")
    _record(db_session, ticket, **_ui_output())
    _derive(db_session, ticket)

    second = _ui_design_run(
        db_session, ticket, run_code="RUN-UI-2", created_at=utcnow() + timedelta(minutes=5)
    )
    _derive(db_session, ticket)
    _derive(db_session, ticket)

    rows = _notices(db_session, ticket)
    assert len(rows) == 2, f"two passes filed {len(rows)} notices"
    assert {row.run_id for row in rows} == {first.id, second.id}


def test_ac8_a_run_less_derivation_carries_a_null_run_id_and_still_dedupes(
    db_session: Session, ticket: Ticket
):
    """D7's fallback, pinned because the obvious spelling breaks the database.

    `Artifact.run_id` is a NULLABLE FK to `agent_runs.id`, so an out-of-band or
    unit-test call with no resolvable run writes `None` — never `""`, which
    violates the constraint — and every run-less write collapses to one row.
    """
    _record(db_session, ticket, **_ui_output())

    _derive(db_session, ticket)
    _derive(db_session, ticket)

    notice = _the_notice(db_session, ticket)
    assert notice.run_id is None, f"run_id is {notice.run_id!r}; a run-less write owes None"


def test_ac8_a_run_of_another_stage_or_agent_is_not_the_producing_run(
    db_session: Session, ticket: Ticket
):
    """D7's identity, asserted against the runs that sit beside it.

    KILLS: `the newest AgentRun for this ticket`, which on a real ticket is
    whatever ran last — the implementer, the reviewer — so the notice would name
    a run that never read the catalog and the dedupe would key on a stranger.
    """
    ui_run = _ui_design_run(db_session, ticket, run_code="RUN-UI-1")
    make_agent_run(
        db_session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code="RUN-IMPL",
        agent_id="backend_implementer",
        stage_key="implement",
        created_at=utcnow() + timedelta(minutes=5),
    )
    _record(db_session, ticket, **_ui_output())

    _derive(db_session, ticket)

    assert _the_notice(db_session, ticket).run_id == ui_run.id


# ---- the write is the ui-design pass's, and nobody else's --------------------------------


def test_another_agents_pass_files_no_notice(db_session: Session, ticket: Ticket):
    """The scope, asserted at the boundary the check already has.

    `missing_ux_answers` returns `""` immediately for any other agent, so the
    component check never ran and there is no refusal to report. KILLS: a notice
    filed from the shared read path, which would file one for every stage of
    every ticket on a machine without the library.
    """
    _record(db_session, ticket, **_ui_output())

    assert _derive(db_session, ticket, agent_id="backend_implementer") == ""
    assert _notices(db_session, ticket) == []


def test_a_no_change_output_files_no_notice(db_session: Session, ticket: Ticket):
    """A design output carrying `no_change_reason` has no surface, so it has no
    component list and the check is not owed. A notice here would claim a check
    that nobody asked for did not run.
    """
    _record(
        db_session,
        ticket,
        no_change_reason="Adds a server-side validator; nothing on screen moves at all",
    )

    assert _derive(db_session, ticket) == ""
    assert _notices(db_session, ticket) == []


def test_a_persuade_surface_files_no_notice(db_session: Session, ticket: Ticket):
    """The catalog check is `operate`'s restraint alone (ux_answers' own scope),
    so a persuade surface never reaches `look_up_blocks` and owes no notice.

    Recorded as a boundary rather than a decision: if a later ticket widens the
    check to every mode, this test is where that shows up.
    """
    _record(
        db_session,
        ticket,
        **_ui_output(mode="persuade", signature_move=[], standard_components=[]),
    )

    assert _derive(db_session, ticket) == ""
    assert _notices(db_session, ticket) == []


def test_no_notice_is_filed_before_any_design_output_is_recorded(
    db_session: Session, ticket: Ticket
):
    """The empty input. A ticket with no recorded answers is HELD for that, and
    the component check never ran because there was no component list to check —
    so the row would be a notice about a check nobody reached.
    """
    assert _derive(db_session, ticket), "a ticket with no design output must still be held"
    assert _notices(db_session, ticket) == []
