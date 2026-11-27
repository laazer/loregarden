"""`{{lg:threshold:KEY}}` resolved at render, before the cap (AC1, AC12 clause i).

The documents the control plane renders carry a placeholder, not a number. Two
things can go wrong quietly and both are tested here: resolving AFTER the cap
(so a placeholder is cut in half and the agent reads half a token), and an
unresolved placeholder emitted raw or deleted (so a de-numbered sentence still
reads as complete).

The full-prompt test goes through the real executor rather than a stub, because
the thing being asserted is that no render path was missed.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.prompt_blocks import ROLE_BODY_CAP, raw_block, titled_block
from loregarden.models.domain import (
    AgentRun,
    ExternalHarness,
    MemoryBriefingAssembly,
    Ticket,
    Workspace,
)
from loregarden.services.seed import seed_database
from loregarden.services.thresholds.interpolate import (
    PLACEHOLDER_PREFIX,
    UnresolvedThreshold,
    resolve_placeholders,
    unresolved_marker,
)
from loregarden.services.workspace_paths import resolve_agent_context_dir
from loregarden.skills.registry import SKILL_PROMPT_CAP, skill_prompt_block
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool
from tests.repo_paths import REPO_ROOT

REPO = Path(REPO_ROOT)
CAP_PLACEHOLDER = "{{lg:threshold:SKILL_PROMPT_CAP}}"


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session)
        yield session


def _render(session: Session, agent_id: str, stage_key: str) -> str:
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket
    workspace = session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="run_thresholds",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        skill_name="",
        stage_key=stage_key,
        external_harness=ExternalHarness.CLAUDE_CODE,
    )
    executor = CliAgentExecutor(session)
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        return executor._build_prompt(
            ticket,
            run,
            {"adapter": "claude"},
            resolve_agent_context_dir(workspace),
            workspace,
            executor._resolve_stage_def(ticket, run),
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )


# --------------------------------------------------------------------------
# AC1 — a placeholder renders the live value
# --------------------------------------------------------------------------


def test_placeholder_renders_live_value():
    text, unresolved = resolve_placeholders(
        f"A skill body is cut at {CAP_PLACEHOLDER} chars.", repo_root=REPO
    )
    assert text == f"A skill body is cut at {SKILL_PROMPT_CAP} chars."
    assert unresolved == []


def test_the_rendered_value_is_read_from_the_code_not_from_a_second_copy():
    """AC7: the registry holds locators, so the rendered value must track the
    constant. Weakness: a hard-coded `3000` in the renderer passes the test
    above forever and drifts the moment the constant changes."""
    with mock.patch("loregarden.skills.registry.SKILL_PROMPT_CAP", 4321):
        # The resolver reads the file, not the imported module, so the value is
        # still the one the source declares.
        text, _ = resolve_placeholders(CAP_PLACEHOLDER, repo_root=REPO)
    assert text == str(SKILL_PROMPT_CAP)
    assert text.isdigit()


@pytest.mark.parametrize(
    "body", ["", "no placeholders here", "a lone {{ brace", "{{lg:other:THING}}"]
)
def test_text_without_a_threshold_placeholder_is_returned_unchanged(body: str):
    text, unresolved = resolve_placeholders(body, repo_root=REPO)
    assert text == body
    assert unresolved == []


def test_unknown_key_is_reported_not_emitted():
    """AC12 clause (i): `[unresolved threshold KEY]` — never raw `{{lg:` braces,
    never deleted, since a silently de-numbered sentence still reads as
    complete."""
    text, unresolved = resolve_placeholders(
        "The cap is {{lg:threshold:NO_SUCH_KEY}} chars.", repo_root=REPO
    )
    assert text == "The cap is [unresolved threshold NO_SUCH_KEY] chars."
    assert text == f"The cap is {unresolved_marker('NO_SUCH_KEY')} chars."
    assert PLACEHOLDER_PREFIX not in text
    assert [u.key for u in unresolved] == ["NO_SUCH_KEY"]
    assert isinstance(unresolved[0], UnresolvedThreshold)
    assert "NO_SUCH_KEY" in unresolved[0].describe()


def test_an_unresolved_placeholder_is_not_deleted():
    """Weakness: substituting `""` removes the brace (passing a `{{lg:` check)
    and leaves 'The cap is  chars', which reads as finished prose."""
    text, _ = resolve_placeholders("{{lg:threshold:NO_SUCH_KEY}}", repo_root=REPO)
    assert text.strip() != ""


def test_a_registered_key_whose_locator_no_longer_resolves_is_reported(tmp_path):
    """A row in the registry is not the same as a value in the code. Weakness:
    reporting only unknown KEYS means a renamed constant renders an empty or
    stale number with nothing said."""
    from tests.threshold_fixtures import python_const, spec

    python_const(tmp_path, "cap.py", "RENAMED", "10")
    rows = (spec("GONE", "python:cap.py:GONE"),)
    text, unresolved = resolve_placeholders(
        "{{lg:threshold:GONE}}", repo_root=tmp_path, thresholds=rows
    )
    assert PLACEHOLDER_PREFIX not in text
    assert [u.key for u in unresolved] == ["GONE"]


@pytest.mark.parametrize(
    "body",
    [
        "{{lg:threshold:}}",
        "{{lg:threshold: }}",
        "{{lg:threshold:A B}}",
        "{{lg:threshold:lower_case}}",
    ],
)
def test_a_malformed_placeholder_is_reported_never_left_raw(body: str):
    """Weakness: a strict pattern that simply does not match leaves `{{lg:` in
    the prompt, which is the one thing AC12 clause (i) forbids outright."""
    text, unresolved = resolve_placeholders(body, repo_root=REPO)
    assert PLACEHOLDER_PREFIX not in text, body
    assert unresolved, body


def test_resolution_does_not_recurse():
    """AC1: `resolve_placeholders` does not recurse and is not invoked on its
    own rendered output. A second pass must be a no-op, so a pathological value
    cannot be re-expanded."""
    once, first_unresolved = resolve_placeholders(
        f"{CAP_PLACEHOLDER} and {{{{lg:threshold:NO_SUCH_KEY}}}}", repo_root=REPO
    )
    twice, second_unresolved = resolve_placeholders(once, repo_root=REPO)
    assert twice == once
    assert [u.key for u in first_unresolved] == ["NO_SUCH_KEY"]
    assert second_unresolved == []


# --------------------------------------------------------------------------
# AC1 — resolution happens BEFORE the cap
# --------------------------------------------------------------------------


def test_placeholder_straddling_the_cap_resolves_first():
    """AC1: resolution happens BEFORE the prompt cap, never after.

    Resolving after capping corrupts exactly the long skill bodies the cap
    exists for: the agent reads `{{lg:thresh` and nothing says so.
    """
    filler = "x" * (SKILL_PROMPT_CAP - len(CAP_PLACEHOLDER) + 5)
    lines = skill_prompt_block("absorb-adapt", f"{filler}{CAP_PLACEHOLDER}")
    rendered = "\n".join(lines)
    assert str(SKILL_PROMPT_CAP) in rendered
    assert "{{lg" not in rendered


def test_a_body_whose_resolved_text_fits_is_not_truncated_at_all():
    """Weakness: resolving before capping but measuring the cap against the
    UNRESOLVED length truncates a body that fits, and the notice says so about
    a size that was never real."""
    body = "A skill body is cut at " + CAP_PLACEHOLDER + " chars.\n"
    rendered = "\n".join(skill_prompt_block("absorb-adapt", body))
    assert "truncated for prompt rendering" not in rendered
    assert str(SKILL_PROMPT_CAP) in rendered


def test_the_truncation_notice_reports_the_resolved_length():
    """The notice is a measurement of what the agent received, so it must count
    the text after resolution, not before."""
    body = CAP_PLACEHOLDER + ("y" * (SKILL_PROMPT_CAP * 2))
    rendered = "\n".join(skill_prompt_block("absorb-adapt", body))
    assert "truncated for prompt rendering" in rendered
    assert "{{lg" not in rendered


def test_titled_block_and_raw_block_both_resolve():
    """AC1 names both choke points. Weakness: wiring only `titled_block` leaves
    every `raw_block` asset (the common-asset modules) unresolved."""
    collected: list[UnresolvedThreshold] = []
    titled = titled_block("## Skill", CAP_PLACEHOLDER, unresolved=collected)
    assert str(SKILL_PROMPT_CAP) in "\n".join(titled)

    raw = raw_block(f"## Module\n{CAP_PLACEHOLDER}\n")
    assert str(SKILL_PROMPT_CAP) in "\n".join(raw)


def test_titled_block_collects_an_unresolved_placeholder_for_the_caller():
    """Mirrors the `truncations` collector: without the collector the executor
    has no way to report, which is how the gatekeeper's contract vanished
    silently (lg-workflow-integrity-91)."""
    collected: list[UnresolvedThreshold] = []
    titled_block("## Skill", "cap is {{lg:threshold:NO_SUCH_KEY}}", unresolved=collected)
    assert [u.key for u in collected] == ["NO_SUCH_KEY"]


def test_an_unresolved_placeholder_in_a_real_run_is_reported_on_the_ticket(session):
    """AC12 clause (i): reported through the existing truncation path in
    `agents/executors/cli.py`.

    Asserted on the artifact a person reads, not on a call to the reporter, so
    a reporter wired to a list nobody attaches fails here.
    """
    from loregarden.models.domain import Artifact, ArtifactKind

    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket
    ticket.description = f"{ticket.description}\n\nThe cap is {{{{lg:threshold:NO_SUCH_KEY}}}}."
    session.add(ticket)
    session.commit()

    prompt = _render(session, "backend_implementer", "implement")
    assert "{{lg" not in prompt
    assert unresolved_marker("NO_SUCH_KEY") in prompt

    artifacts = session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.ERROR)
    ).all()
    assert any("NO_SUCH_KEY" in (a.content_json or "") for a in artifacts), [
        a.title for a in artifacts
    ]


def test_no_placeholder_survives_a_full_stage_prompt(session):
    """AC1: an unresolved placeholder is reported, never emitted. Run over a
    real assembled prompt because the risk is a render path nobody wired."""
    for agent_id, stage_key in (
        ("backend_implementer", "implement"),
        ("static_qa", "testing"),
        ("planner", "plan"),
    ):
        prompt = _render(session, agent_id, stage_key)
        assert "{{lg:" not in prompt, (agent_id, stage_key)
        assert "[unresolved threshold" not in prompt, (agent_id, stage_key)


def test_the_externally_driven_harness_is_not_a_second_render_path(session):
    """Weakness: resolution added to one assembly branch and not the other.
    Both harness shapes assemble through the same blocks and must both be clean."""
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket
    workspace = session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="run_thresholds_ext",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        skill_name="",
        stage_key="implement",
        external_harness=ExternalHarness.CURSOR,
    )
    executor = CliAgentExecutor(session)
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "cursor"}):
        prompt = executor._build_prompt(
            ticket,
            run,
            {"adapter": "cursor"},
            resolve_agent_context_dir(workspace),
            workspace,
            executor._resolve_stage_def(ticket, run),
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )
    assert "{{lg:" not in prompt


def _prompt_with(session: Session, *, agent: dict, skill_name: str = "") -> str:
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket
    workspace = session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="run_thresholds_cap",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        skill_name=skill_name,
        stage_key="implement",
        external_harness=ExternalHarness.CLAUDE_CODE,
    )
    executor = CliAgentExecutor(session)
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        return executor._build_prompt(
            ticket,
            run,
            agent,
            resolve_agent_context_dir(workspace),
            workspace,
            executor._resolve_stage_def(ticket, run),
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )


@pytest.mark.parametrize("block", ["role_body", "skill"])
def test_no_prompt_cap_cuts_a_placeholder_in_half(session, block: str):
    """AC1: resolution happens BEFORE the prompt cap, never after — at EVERY cap
    the executor applies, not just the skill one.

    Tested as a pattern because the defect is per-cap: `cli.py:976` slices the
    role body at `ROLE_BODY_CAP` before `titled_block` ever sees it, so a body
    an operator grew past the cap reaches the agent carrying raw
    `{{lg:threshold:` braces, with nothing on the ticket saying so (AC12 clause
    i). Every other capped block in `_build_prompt` passes its cap to
    `titled_block`, which resolves first.
    """
    cap = ROLE_BODY_CAP if block == "role_body" else SKILL_PROMPT_CAP
    body = "Q" * (cap - len(CAP_PLACEHOLDER) + 5) + CAP_PLACEHOLDER + "\ntail\n"
    if block == "role_body":
        prompt = _prompt_with(session, agent={"adapter": "claude", "role_body": body})
    else:
        with mock.patch("loregarden.agents.executors.cli.get_skill", return_value=body):
            prompt = _prompt_with(session, agent={"adapter": "claude"}, skill_name="absorb-adapt")

    assert PLACEHOLDER_PREFIX not in prompt, f"{block}: a cap cut a placeholder in half"
    assert str(SKILL_PROMPT_CAP) in prompt, f"{block}: the live value never reached the prompt"
