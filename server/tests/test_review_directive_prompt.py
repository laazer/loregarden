"""R9 — the block is injected per lane, capped, and honest about truncation.

These go through `CliAgentExecutor._build_prompt`, not through the adapter: three
things can only be seen from there — that the block reaches a lane's prompt at
all, that it reaches no other agent, and that the cap is `titled_block`'s rather
than a slice of the adapter's own (a `body[:cap]` passes every length assertion
and makes no `PromptTruncation` for anyone to report).

Patterned on `test_verified_locations_prompt.py`, which pins the same three
things for the sibling block landed by lg-code-knowledge-283.
"""

from __future__ import annotations

import inspect
import json

import pytest
from loregarden.agents import review_directive_context as adapter
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.review_directive_context import HEADING
from loregarden.config import Settings, settings
from loregarden.models.domain import (
    AgentRun,
    MemoryBriefingAssembly,
    Ticket,
    WorkflowStageDef,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.finding_bar import JUDGING_AGENTS
from loregarden.services.review_directive import catalog as cat
from loregarden.services.workspace_paths import resolve_agent_context_dir

LANES = ("architecture_reviewer", "security_reviewer", "static_qa", "visual_qa")

#: Agents the directive is withheld from. Every one is given `stage_key="review"`
#: below, so a gate written on the stage key passes every positive test in this
#: file and fails these.
OUTSIDERS = ("backend_implementer", "frontend_implementer", "verifier", "planner", "spec")

SETTING = "review_directive_block_chars"


def _ticket(session, workspace: Workspace, external_id: str) -> Ticket:
    ticket = Ticket(
        title="Route risk classes to their authority docs",
        description="The directive is rendered per lane.",
        external_id=external_id,
        workspace_id=workspace.id,
        acceptance_criteria_json='["The block renders."]',
    )
    session.add(ticket)
    session.commit()
    return ticket


def _stage(agent_id: str) -> WorkflowStageDef:
    return WorkflowStageDef(
        key="review",
        name="Review",
        order=1,
        stage_type="agent",
        agent_id=agent_id,
        skill_name="",
    )


def _prompt(
    session,
    *,
    agent_id: str,
    external_id: str,
    stage_key: str = "review",
    changed: tuple[str, ...] = (),
) -> str:
    workspace = session.query(Workspace).filter_by(slug="loregarden").one()
    ticket = _ticket(session, workspace, external_id)
    if changed:
        # An earlier stage's run is the only place changed paths come from
        # (`review_dispatch.changed_paths_outside_stage`). No run at all is
        # unknown, which is a different render.
        prior = AgentRun(
            run_code=f"run_prior_{external_id}",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            agent_id="backend_implementer",
            stage_key="implement",
            changed_paths_json=json.dumps(list(changed)),
            changed_paths_recorded_at=utcnow(),
        )
        session.add(prior)
        session.commit()
    run = AgentRun(
        run_code=f"run_{external_id}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id=agent_id,
        stage_key=stage_key,
        skill_name="",
    )
    return CliAgentExecutor(session)._build_prompt(
        ticket,
        run,
        {"role_body": "role"},
        resolve_agent_context_dir(workspace),
        workspace,
        _stage(agent_id),
        assembly_source=MemoryBriefingAssembly.DISPATCH,
    )


def _section(prompt: str) -> str:
    assert HEADING in prompt, "the directive is not in the prompt"
    return prompt.split(HEADING, 1)[1].split("\n## ", 1)[0].strip("\n")


# ---------------------------------------------------------------------------
# R9.a/b — who gets it.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lane", LANES)
def test_each_review_lanes_prompt_carries_the_directive(db_session, lane):
    """R9.a, first half. Without this, R1–R5 are claims about a block nothing
    proves a reviewer ever received."""
    prompt = _prompt(db_session, agent_id=lane, external_id=f"rd-in-{lane}")

    assert HEADING in prompt


@pytest.mark.parametrize("agent_id", OUTSIDERS)
def test_no_other_agent_gets_the_directive_even_on_the_review_stage(db_session, agent_id):
    """R9.b, and the mutation that matters: `stage_key` is `review` in every one
    of these cases, so a gate written on the stage key passes the four tests
    above and hands an implementer a block telling it not to report things."""
    prompt = _prompt(
        db_session, agent_id=agent_id, external_id=f"rd-out-{agent_id}", stage_key="review"
    )

    assert HEADING not in prompt


def test_the_lane_set_is_a_frozenset_of_agent_ids_all_of_which_judge():
    """The precedent is `finding_bar.JUDGING_AGENTS`. Gating on the id rather
    than the stage key is what makes the test above possible at all."""
    lanes = [
        value
        for value in vars(adapter).values()
        if isinstance(value, frozenset) and value & set(LANES)
    ]

    assert lanes, f"no frozenset of lane ids in {adapter.__name__}"
    assert any(value == frozenset(LANES) for value in lanes), lanes
    assert frozenset(LANES) <= JUDGING_AGENTS


def test_the_adapter_itself_refuses_a_non_lane(db_session):
    """The gate lives in the adapter, so the footprint in `cli.py` stays one
    `titled_block(…)` entry — `-282`, `-2862` and `-2816` all plan to change it."""
    session = db_session
    workspace = session.query(Workspace).filter_by(slug="loregarden").one()
    ticket = _ticket(session, workspace, "rd-adapter-gate")
    run = AgentRun(
        run_code="run_rd_adapter_gate",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        stage_key="review",
    )
    session.add(run)
    session.commit()

    body = adapter.build_review_directive_context(
        session, ticket, workspace, settings.repo_root, run
    )

    assert body == ""


def test_the_injection_is_one_entry_in_the_existing_ordered_block_list():
    """R9's constraint: one import and one block entry in `cli.py` and nothing
    else. A second call site is a second thing for three siblings to merge."""
    source = inspect.getsource(CliAgentExecutor._build_prompt)

    assert source.count("build_review_directive_context") == 1


# ---------------------------------------------------------------------------
# R9.a — this lane's rows, not another lane's.
# ---------------------------------------------------------------------------


def test_the_security_lanes_prompt_carries_security_rows_and_not_visual_qa_only_rows(db_session):
    """R9.a's second half, asserted through the assembled prompt rather than the
    renderer: a correct renderer wired to a lane-agnostic adapter produces
    exactly one block for all four lanes, and every render test still passes."""
    prompt = _prompt(db_session, agent_id="security_reviewer", external_id="rd-sec-rows")
    body = _section(prompt)

    mine = {row.script for row in cat.GATE_COVERAGE if "security_reviewer" in row.lanes}
    theirs = {
        row.script
        for row in cat.GATE_COVERAGE
        if row.lanes == ("visual_qa",) or set(row.lanes) == {"visual_qa"}
    }

    assert mine, "the catalog declares no gate for the security lane"
    for script in sorted(mine):
        assert script in body, f"{script} is the security lane's and did not reach it"
    for script in sorted(theirs - mine):
        assert script not in body, f"{script} is visual_qa's alone but reached security_reviewer"


def test_the_assembled_prompt_carries_the_budget_as_a_resolved_number(db_session):
    """R2.a at the only level that matters. `titled_block` resolves
    `{{lg:threshold:…}}` before it measures the cap; a block that reaches the
    agent carrying raw braces, or `[unresolved threshold …]`, is the one thing
    the placeholder mechanism forbids outright."""
    body = _section(_prompt(db_session, agent_id="static_qa", external_id="rd-budget"))

    assert "{{lg:threshold:" not in body
    assert "[unresolved threshold" not in body
    assert str(cat.FINDING_BUDGET) in body


def test_unknown_changed_paths_produce_a_different_block_than_a_recorded_diff(db_session):
    """R5.c through the real seam. `changed_paths_outside_stage` returns `None`
    when no run recorded anything — which is what a ticket whose implement stage
    has not run yet looks like, i.e. the first review round of a reworked
    ticket. Collapsing it to `set()` is one character."""
    unknown = _section(_prompt(db_session, agent_id="architecture_reviewer", external_id="rd-unk"))
    known = _section(
        _prompt(
            db_session,
            agent_id="architecture_reviewer",
            external_id="rd-known",
            changed=("server/loregarden/db/versions/review_directive_in_roles.py",),
        )
    )

    assert unknown != known


# ---------------------------------------------------------------------------
# R9.c/d — the cap.
# ---------------------------------------------------------------------------


def test_the_setting_exists_and_reads_from_the_loregarden_env_prefix(monkeypatch):
    """The prefix is the one thing a `Settings` field cannot be proven to have
    by reading its default."""
    assert isinstance(getattr(Settings(), SETTING), int)
    assert getattr(Settings(), SETTING) > 0

    monkeypatch.setenv(f"LOREGARDEN_{SETTING.upper()}", "2048")

    assert getattr(Settings(), SETTING) == 2048


@pytest.mark.parametrize("lane", LANES)
def test_the_default_cap_does_not_bite_this_lane(db_session, lane):
    """A cap below the block it caps truncates every round, which is a cost
    nobody chose. R9.d bounds the block at 4,000 characters; the default cap has
    to sit above the fullest lane, not below it. One lane per test: four prompt
    builds in one case runs past the stage's per-test second."""
    body = _section(_prompt(db_session, agent_id=lane, external_id=f"rd-cap-{lane}"))

    assert len(body) <= getattr(Settings(), SETTING), (len(body), getattr(Settings(), SETTING))


def test_a_cut_block_is_cut_by_titled_block_and_the_cut_is_reported(
    db_session, monkeypatch, caplog
):
    """R9.c. The mutation: cap inside the adapter with `body[:cap]`. The length
    assertion passes, nothing cuts at a section boundary, and no
    `PromptTruncation` exists for the executor to report — a silent truncation,
    which is what the criterion forbids by name."""
    monkeypatch.setattr(settings, SETTING, 400)

    with caplog.at_level("WARNING"):
        prompt = _prompt(db_session, agent_id="architecture_reviewer", external_id="rd-cut")

    assert len(_section(prompt)) <= 400
    cuts = [
        record
        for record in caplog.records
        if "Prompt block truncated" in record.getMessage() and HEADING in record.getMessage()
    ]
    assert cuts, "the cut was made with no PromptTruncation to report it"
    assert "400 cap" in cuts[0].getMessage()


def test_a_failure_to_build_the_block_is_reported_rather_than_rendered_as_silence(
    db_session, monkeypatch
):
    """Not a criterion; the failure mode the sibling adapter was shaped around.
    `""` must mean one thing only — this prompt is not a lane's. A caught
    exception returning `""` is indistinguishable from "not a lane", so a
    reviewer silently loses the negative list, the budget and the table at once
    and the prompt still looks complete."""

    def boom(*args, **kwargs):
        raise RuntimeError("the catalog could not be rendered")

    monkeypatch.setattr(adapter, "review_directive_block", boom, raising=False)

    prompt = _prompt(db_session, agent_id="visual_qa", external_id="rd-failure")

    assert HEADING in prompt, "a build failure erased the block instead of reporting itself"
    assert "could not" in _section(prompt).lower()
