"""blobert's bot playthrough: where it sits, when it runs, and what its pass must leave."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.agents.executors.tool_auto_approve import cli_auto_approve
from loregarden.agents.registry import PLAYTESTER_AGENT_ID
from loregarden.db.versions.blobert_playthrough_stage import (
    BRIEF,
    DISPATCH_PATHS,
    STAGE,
    TEMPLATE,
    m_blobert_playthrough_stage,
)
from loregarden.models.domain import (
    ArtifactKind,
    BlockKind,
    OrchestrationRunStatus,
    ParallelAgentSpec,
    RunStatus,
    StageReportStatus,
    TicketState,
    Workspace,
)
from loregarden.services import parallel_stage, playtest_film, review_relens
from loregarden.services.gates.gate_prep import gate_prep_target
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.review_dispatch import skip_reason
from loregarden.services.review_kit import ingest_review_kit
from loregarden.services.stages import stage_verdict
from loregarden.services.studio_routing import is_agentless_stage
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.testing.factories import make_artifact, make_orchestration_run
from sqlmodel import Session
from tests.factories import make_workspace_ticket
from tests.template_move_helpers import (
    bound_workspace,
    current_stage_after_a_read,
    forget_template,
    instance_of,
    pass_stage,
    template,
    ticket_on,
)

HEAD = "a" * 40
MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 200
SPEC = ParallelAgentSpec(agent_id=PLAYTESTER_AGENT_ID, dispatch_when_paths=DISPATCH_PATHS)


@pytest.fixture
def blobert(db_session: Session) -> Workspace:
    forget_template(db_session, TEMPLATE)  # re-seeded from its YAML, which has no such stage
    return bound_workspace(db_session, "blobert", TEMPLATE)


def _migrate(isolated_db, session: Session) -> None:
    session.commit()
    with isolated_db.begin() as conn:
        m_blobert_playthrough_stage(conn)
    session.expire_all()


def _keys(session: Session) -> list[str]:
    stages = json.loads(template(session, TEMPLATE).stages_json)
    return [stage["key"] for stage in sorted(stages, key=lambda s: s["order"])]


# ---- the stage ------------------------------------------------------------------------


def test_the_playthrough_goes_in_once_and_the_playtest_stays_a_persons(
    isolated_db, db_session: Session, blobert: Workspace
):
    before, version = _keys(db_session), template(db_session, TEMPLATE).version
    ticket = ticket_on(
        db_session, blobert, "new", state=TicketState.BACKLOG, stage_key="plan", pinned=False
    )

    _migrate(isolated_db, db_session)
    _migrate(isolated_db, db_session)

    at = before.index("playtest")
    assert _keys(db_session) == [*before[:at], STAGE, *before[at:]]
    assert template(db_session, TEMPLATE).version == version + 1
    assert instance_of(db_session, ticket).template_version == version + 1

    _, stages = resolve_ticket_stages(db_session, ticket)
    playtest = next(s for s in stages if s.key == "playtest")
    assert is_agentless_stage(playtest) and playtest.exit_actions_enabled
    # The implementer still owes the person's steps; the bot's stage does not take that over.
    assert gate_prep_target(stages, "implement") == playtest
    assert gate_prep_target(stages, STAGE) is None
    assert pass_stage(db_session, ticket, "ac_gate") == STAGE
    assert pass_stage(db_session, ticket, STAGE) == "playtest"


@pytest.mark.parametrize("pinned", [True, False])
def test_a_ticket_at_its_playtest_is_not_sent_back_for_a_bot(
    isolated_db, db_session: Session, blobert: Workspace, pinned: bool
):
    done = dict.fromkeys(_keys(db_session)[:-3], "done")
    ticket = ticket_on(
        db_session,
        blobert,
        f"waiting-{pinned}",
        state=TicketState.IN_PROGRESS,
        stage_key="playtest",
        statuses=done,
        pinned=pinned,
    )

    _migrate(isolated_db, db_session)

    assert current_stage_after_a_read(db_session, ticket) == "playtest"


def test_it_runs_only_for_a_change_to_what_the_game_loads():
    assert skip_reason(SPEC, {"scripts/player/player_controller_3d.gd"}) == ""
    assert skip_reason(SPEC, {"asset_generation/python/player_exports/x.glb"}) == ""
    assert skip_reason(SPEC, {"asset_generation/web/frontend/src/App.tsx", "tests/ci/x.py"})


def test_a_rework_of_the_game_is_played_again():
    """Its reads miss almost every game file, so they cannot be what its pass rests on."""
    changed = {"scripts/enemy/enemy.gd"}
    assert review_relens._decide_by_what_it_ran(SPEC, None, changed).rerun is True
    assert review_relens._decide_by_what_it_ran(SPEC, None, {"docs/x.md"}).rerun is False


# ---- its pass -------------------------------------------------------------------------


def _attach(session: Session, ticket, path: Path, *, sha: str) -> None:
    content = ingest_review_kit(ticket.id, {"review": {"screenshots": [{"path": str(path)}]}})
    artifact = make_artifact(
        session, ticket_id=ticket.id, kind=ArtifactKind.EVIDENCE, title="win", content=content
    )
    artifact.evidence_kind, artifact.commit_sha = "real_surface", sha
    session.add(artifact)
    session.commit()


def test_a_pass_is_held_until_the_video_of_this_build_is_attached(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(playtest_film, "resolve_head_sha", lambda *_: HEAD)
    ticket = make_workspace_ticket(db_session, "bot-win")
    film, still = tmp_path / "win.mp4", tmp_path / "shot.png"
    film.write_bytes(MP4)
    still.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    def held() -> list:
        signals = stage_verdict._folded_pass_held_signals(
            db_session, ticket, PLAYTESTER_AGENT_ID, stage_key=STAGE
        )
        return [s for s in signals if s.source == "win_film"]

    _attach(db_session, ticket, still, sha=HEAD)
    _attach(db_session, ticket, film, sha="b" * 40)
    (signal,) = held()
    assert signal.outcome is StageReportStatus.BLOCKED
    assert "No video of a won run" in signal.detail

    _attach(db_session, ticket, film, sha=HEAD)
    assert held() == []
    assert playtest_film.missing_win_film(db_session, ticket, agent_id="static_qa") == ""


# ---- running unattended ---------------------------------------------------------------


def _reported(status: str, **fields) -> str:
    report = json.dumps({"status": status, "confidence": 0.9, **fields})
    return f"<<<LOREGARDEN_STAGE_REPORT>>>\n{report}\n<<<END_STAGE_REPORT>>>\n"


@pytest.mark.parametrize(
    ("report", "stage", "kind"),
    [
        # A pass with no video, and a game that did not start: nothing for the implementer.
        (_reported("pass"), STAGE, BlockKind.HARNESS),
        (
            _reported("blocked", blocked_kind="harness", reroute_context="Godot did not start"),
            STAGE,
            BlockKind.HARNESS,
        ),
        (
            _reported(
                "blocked",
                blocked_kind="decision",
                reroute_context="Both seeds were lost",
                options=["Accept it", "Send it back"],
            ),
            STAGE,
            BlockKind.DECISION,
        ),
        # A game this ticket broke is the implementer's.
        (_reported("needs_rework", reroute_context="player.gd:7 null"), "implement", None),
    ],
)
def test_only_a_broken_game_goes_back_to_the_implementer(
    isolated_db,
    db_session: Session,
    blobert: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    report: str,
    stage: str,
    kind: BlockKind | None,
):
    monkeypatch.setattr(playtest_film, "resolve_head_sha", lambda *_: HEAD)
    done = dict.fromkeys(_keys(db_session)[:-3], "done")
    _migrate(isolated_db, db_session)
    ticket = ticket_on(
        db_session,
        blobert,
        "played",
        state=TicketState.IN_PROGRESS,
        stage_key=STAGE,
        statuses=done,
    )
    _, stages = resolve_ticket_stages(db_session, ticket)
    # No repair turn, so what is left is the block itself.
    orch_run = make_orchestration_run(
        db_session,
        ticket_id=ticket.id,
        workspace_id=blobert.id,
        status=OrchestrationRunStatus.RUNNING,
    )
    orch_run.auto_repair = False
    db_session.add(orch_run)
    result = parallel_stage.member_result(
        PLAYTESTER_AGENT_ID,
        status=RunStatus.SUCCEEDED,
        stdout=report,
        stderr="",
        session=db_session,
        ticket=ticket,
        stage_def=next(s for s in stages if s.key == STAGE),
    )

    parallel_stage.reconcile_parallel_stage(db_session, ticket, orch_run, STAGE, [result])

    db_session.refresh(ticket)
    assert (ticket.workflow_stage_key, ticket.block_kind) == (stage, kind)


def test_the_brief_s_command_needs_no_approval_under_blobert_s_profile():
    profile = resolve_orchestration_profile(
        Workspace(slug="blobert", name="blobert", orchestration_profile_slug="blobert")
    )
    command = next(line.strip(" `") for line in BRIEF.splitlines() if "film play --seed" in line)

    def decide(text: str):
        return cli_auto_approve(
            "Bash", {"command": text}, interactive=False, policy=profile.approvals
        )

    assert decide(command) is not None
    assert decide("sleep 540") is not None
    reads = [line.strip(" `") for line in BRIEF.splitlines() if "| jq " in line]
    assert len(reads) == 2 and all(decide(read) is not None for read in reads)
    assert decide(f"{command} && git push") is None
    assert decide(f"{command} > out.txt") is None
    assert decide(command.replace("film play", "film playback")) is None
