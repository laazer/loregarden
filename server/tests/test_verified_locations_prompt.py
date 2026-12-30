"""Injection, gating and configuration: criteria 1, 5 and 6 of VL.

These tests go through `CliAgentExecutor._build_prompt` rather than the adapter,
because the block the ticket asks for is a block in an implementer's prompt.
Three things can only be seen from here: that it reaches the prompt at all, that
it reaches no other agent, and that the outer cap is applied through
`titled_block(cap=…, truncations=…)` rather than by a slice of the adapter's own.

The seeded workspace stands on this repository, so the brief these tests render
is computed over this tree. The ticket text names `run_git` for that reason.
"""

from __future__ import annotations

import inspect

import pytest
from loregarden.agents import verified_locations_context as adapter
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.verified_locations_context import HEADING
from loregarden.config import Settings, settings
from loregarden.models.domain import (
    AgentRun,
    MemoryBriefingAssembly,
    Ticket,
    WorkflowStageDef,
    Workspace,
)
from loregarden.services.workspace_paths import resolve_agent_context_dir

#: A3: the four implementer agent ids with measured implement runs in this
#: workspace. R8 gates on this set, not on `stage_key`.
IMPLEMENTERS = (
    "backend_implementer",
    "frontend_implementer",
    "fullstack_implementer",
    "implementation_backend",
    "implementation_frontend",
)
#: Agents the brief is deliberately withheld from. Every one of these is given
#: `stage_key="implement"` below, so a gate written on the stage key passes
#: every positive test in this file and fails these.
OUTSIDERS = ("verifier", "spec", "test_designer", "planner", "static_qa")

#: The four `Settings` fields R6 names, with A5's defaults.
BUDGET_DEFAULTS = {
    "verified_locations_excerpt_total_chars": 9000,
    "verified_locations_excerpt_per_file_chars": 4000,
    "verified_locations_block_chars": 16000,
    "verified_locations_enabled": True,
}

#: A symbol this repository defines, so the brief has something real to pin.
NAMED_SYMBOL = "run_git"


def _ticket(session, workspace: Workspace, external_id: str) -> Ticket:
    ticket = Ticket(
        title=f"Change `{NAMED_SYMBOL}`",
        description=f"`{NAMED_SYMBOL}` is the only git seam.",
        external_id=external_id,
        workspace_id=workspace.id,
        acceptance_criteria_json='["It still runs."]',
    )
    session.add(ticket)
    session.commit()
    return ticket


def _stage(agent_id: str) -> WorkflowStageDef:
    return WorkflowStageDef(
        key="implement",
        name="Implement",
        order=1,
        stage_type="agent",
        agent_id=agent_id,
        skill_name="",
    )


def _prompt(session, *, agent_id: str, stage_key: str = "implement", external_id: str) -> str:
    workspace = session.query(Workspace).filter_by(slug="loregarden").one()
    ticket = _ticket(session, workspace, external_id)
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
    """The brief's own body inside *prompt*, without its heading.

    The two newlines stripped here are the block framing's, not the body's:
    `titled_block` emits `["", title, body]` and the executor joins every block
    with a newline, so one newline arrives before the body and one after it from
    the next block's own leading blank. `verified_locations_block_chars` caps the
    BODY, which is what `titled_block` measures and what the cut report names, so
    counting those two would hold the implementation to `cap - 2`.
    """
    assert HEADING in prompt, "the block is not in the prompt"
    return prompt.split(HEADING, 1)[1].split("\n## ", 1)[0].strip("\n")


# --------------------------------------------------------------------------
# Criterion 1 / R8 — the gate.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("agent_id", IMPLEMENTERS)
def test_each_implementer_prompt_carries_the_block(db_session, agent_id):
    """Criterion 1's first half, for all four ids A3 names. Gating on one id and
    letting the other three run without the brief is invisible otherwise."""
    prompt = _prompt(db_session, agent_id=agent_id, external_id=f"vl-in-{agent_id}")

    assert HEADING in prompt


@pytest.mark.parametrize("agent_id", OUTSIDERS)
def test_a_prompt_for_any_other_agent_carries_no_block_even_on_the_implement_stage(
    db_session, agent_id
):
    """Criterion 1's second half, and the mutation that matters: `stage_key` is
    `implement` in every one of these cases. A gate written on the stage key
    hands the brief to the verifier, which `cli.py` deliberately starves of
    inherited context for exactly this reason."""
    prompt = _prompt(
        db_session,
        agent_id=agent_id,
        stage_key="implement",
        external_id=f"vl-out-{agent_id}",
    )

    assert HEADING not in prompt


def test_the_gate_is_a_frozenset_of_agent_ids(db_session):
    """R8's precedent is `services/finding_bar.py:61` `JUDGING_AGENTS`. Asserted
    on the value rather than on a name this spec does not fix, so the
    implementer may call it what it likes."""
    sets = [
        value
        for value in vars(adapter).values()
        if isinstance(value, frozenset) and value & set(IMPLEMENTERS)
    ]
    assert sets, f"no frozenset of agent ids in {adapter.__name__}"
    assert any(value == frozenset(IMPLEMENTERS) for value in sets), sets


def test_the_adapter_itself_is_what_refuses_a_non_implementer(db_session):
    """The gate lives in the adapter, so the one `titled_block(…)` entry in
    `cli.py`'s ordered list stays the whole footprint in a file two siblings
    also plan to change."""
    session = db_session
    workspace = session.query(Workspace).filter_by(slug="loregarden").one()
    ticket = _ticket(session, workspace, "vl-adapter-gate")
    run = AgentRun(
        run_code="run_vl_adapter_gate",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="verifier",
        stage_key="implement",
    )
    session.add(run)
    session.commit()

    body = adapter.build_verified_locations_context(
        session, ticket, workspace, settings.repo_root, run
    )

    assert body == ""


# --------------------------------------------------------------------------
# Criterion 6 / R6 — the four settings.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "default"), sorted(BUDGET_DEFAULTS.items()))
def test_settings_exposes_the_field_with_the_documented_default(field, default):
    """Criterion 6's defaults. A5: these are autodev-studio's numbers, and they
    are fields rather than constants because the ticket calls them a starting
    point to be tuned against our own measured spend."""
    assert getattr(Settings(), field) == default


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("verified_locations_excerpt_total_chars", "4321", 4321),
        ("verified_locations_excerpt_per_file_chars", "1234", 1234),
        ("verified_locations_block_chars", "2048", 2048),
        ("verified_locations_enabled", "false", False),
    ],
)
def test_each_field_reads_from_the_loregarden_env_prefix(monkeypatch, field, raw, expected):
    """Criterion 6's env half. The prefix is the one thing a `Settings` field
    cannot be proven to have by reading its default."""
    monkeypatch.setenv(f"LOREGARDEN_{field.upper()}", raw)

    assert getattr(Settings(), field) == expected


def test_a_non_default_budget_changes_the_block_that_is_produced(db_session, monkeypatch):
    """Criterion 6's "changes the block produced". Paired with the env test
    above: that one proves the environment reaches the field, this one proves
    the field reaches the brief. A field nothing reads satisfies both halves
    separately and neither together."""
    generous = _prompt(db_session, agent_id=IMPLEMENTERS[0], external_id="vl-budget-wide")
    monkeypatch.setattr(settings, "verified_locations_excerpt_total_chars", 200)
    monkeypatch.setattr(settings, "verified_locations_excerpt_per_file_chars", 200)
    thrifty = _prompt(db_session, agent_id=IMPLEMENTERS[0], external_id="vl-budget-thin")

    assert len(_section(thrifty)) < len(_section(generous))


def test_the_kill_switch_emits_no_block_at_all(db_session, monkeypatch):
    """Criterion 6's last clause. R6: the switch exists so
    lg-code-knowledge-3242 can produce a reproducible "before" on the same
    ticket and the same tree, which a shorter block cannot."""
    monkeypatch.setattr(settings, "verified_locations_enabled", False)

    prompt = _prompt(db_session, agent_id=IMPLEMENTERS[0], external_id="vl-switched-off")

    assert HEADING not in prompt


# --------------------------------------------------------------------------
# Criterion 5 / R6 — the outer cap.
# --------------------------------------------------------------------------


def test_the_block_is_capped_through_titled_block_and_the_cut_is_reported(
    db_session, monkeypatch, caplog
):
    """Criterion 5. The cap has to be `titled_block`'s, not a slice: that is
    what cuts at a section boundary and records a `PromptTruncation`. A
    `body[:cap]` of the adapter's own passes a length assertion and is the
    defect lg-workflow-integrity-91 was filed for."""
    monkeypatch.setattr(settings, "verified_locations_block_chars", 600)

    with caplog.at_level("WARNING"):
        prompt = _prompt(db_session, agent_id=IMPLEMENTERS[0], external_id="vl-capped")

    assert len(_section(prompt)) <= 600
    cuts = [
        record
        for record in caplog.records
        if "Prompt block truncated" in record.getMessage() and HEADING in record.getMessage()
    ]
    assert cuts, "the cut was made without a PromptTruncation to report it"
    assert "600 cap" in cuts[0].getMessage()


def test_the_injection_is_one_entry_in_the_existing_ordered_block_list():
    """VL risk 6: siblings 1190 and 1684 also plan to change `cli.py`, so the
    footprint there is one `titled_block(…)` entry and all the logic lives in
    new files. A second call site is a second thing to merge."""
    source = inspect.getsource(CliAgentExecutor._build_prompt)

    assert source.count("build_verified_locations_context") == 1


@pytest.mark.parametrize("cap", [600, 4000, 16000])
def test_a_cut_block_says_in_its_own_text_that_it_was_cut(db_session, monkeypatch, caplog, cap):
    """Criterion 5's second clause, and R6's own sentence: "the brief states its
    own budget and what it dropped — the cut is reported in the agent's own
    text, not only in a log."

    The body states a budget it then silently exceeds. `render` emits only
    `### ` headings (deliberately, so the block cannot read as two blocks), and
    `prompt_blocks._cut_at_section` looks for `\\n## ` or `\\n# ` only — so the
    outer cut finds no boundary, hard-cuts mid-line, and leaves the body's own
    "the excerpts below share N chars" standing above excerpts that are no
    longer there. Parameterised over three caps including the production
    default, because the measured brief for a ticket of this size is 28,320
    chars against a 16,000 cap: the cut is the normal case, not an edge.
    """
    monkeypatch.setattr(settings, "verified_locations_block_chars", cap)

    with caplog.at_level("WARNING"):
        prompt = _prompt(db_session, agent_id=IMPLEMENTERS[0], external_id=f"vl-cut-says-{cap}")

    body = _section(prompt)
    was_cut = [
        record
        for record in caplog.records
        if "Prompt block truncated" in record.getMessage() and HEADING in record.getMessage()
    ]
    if not was_cut:
        pytest.skip(f"the brief fits inside {cap} chars, so there is no cut to report")

    assert "dropped to the block cap" in body, (
        "the block was cut and its own text does not say so: the agent reads a "
        "budget line claiming excerpts that the cut removed, and only the log "
        "and the ticket artifact know. R6 requires the cut in the agent's text."
    )
