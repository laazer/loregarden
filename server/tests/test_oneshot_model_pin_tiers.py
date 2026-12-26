"""Which tiers a one-shot turn supplies, at the edges the happy path cannot see (1428).

`tests/test_oneshot_model_pins` asks the question the ticket was filed for: the
`repair` agent is pinned to sonnet, the turn runs on claude, and its pin has to
reach argv. Every assertion there is taken on a claude turn, which is the one
arrangement in which R1's gate cannot be observed at all. Arming the tier is
two decisions, not one:

    pins_apply = adapter_model_pins_apply(pin_adapter=CliAdapter.CLAUDE, selected_adapter=selected)
    resolve_model_for_adapter(selected, workspace, agent_model=agent_model if pins_apply else "")

Delete the gate and thread the pin unconditionally and that module stays green,
because every turn it drives runs on claude. What a dropped gate sends is a
model id from the wrong provider's namespace to a CLI that will reject it, on
exactly the runs an operator switched the provider for.

The gate's `pin_adapter` is the literal `CliAdapter.CLAUDE`, not something read
off the agent: since lg-protocol-executors-1612 an agent declares no CLI, so
every remaining `default_model` is Claude-authored by construction. An earlier
round of this ticket threaded an `agent_adapter` beside the pin and gated on
it; `StudioAgent` has no such column, so that read was always `""` and the gate
forwarded every pin, and the landed census in
`test_agent_cli_absence_edges::test_r2_no_production_caller_passes_agent_adapter`
refuses any production caller that passes one. `resolve_cli_invocation` has
carried this gate since the pins existed (`cli_adapters.py:1034`) and passes the
same literal; the one-shot path is adopting it, so the one-shot path is tested
for it.

The other three groups are the tiers around the new one: `env` still outranks
it, the cursor branch of R3 reports a model at all, and the effort pin reaches
both argv and the invocation, since `record_usage` reads `invocation.effort`
into `agent_runs.effort` with exactly the same fallback the model has.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.agents.cli_adapters import build_triage_invocation
from loregarden.models.domain import Workspace
from loregarden.services.cli_settings import CURSOR_EFFORT_MODELS

#: A model id in cursor's namespace. `claude` would reject it, which is the
#: point: a pin authored for one provider is not a pin for another.
CURSOR_PIN = next(iter(sorted(CURSOR_EFFORT_MODELS)))

#: The claude model the workspace is on, so a dropped pin is distinguishable
#: from `claude_triage_invocation`'s own `DEFAULT_CHAT_CLAUDE_MODEL` fallback.
WORKSPACE_CLAUDE_MODEL = "opus"


@pytest.fixture(autouse=True)
def no_env_tier(monkeypatch):
    """No tier above the pins, unless a test puts one there itself.

    conftest forces `LOREGARDEN_CLI_ADAPTER=local` so nothing shells out to a
    real CLI; these tests build argv and never start a process, and the whole
    question is which model a *claude* or *cursor* invocation carries.
    """
    for name in (
        "LOREGARDEN_CLI_ADAPTER",
        "LOREGARDEN_CLAUDE_MODEL",
        "LOREGARDEN_CURSOR_MODEL",
        "LOREGARDEN_TRIAGE_CLAUDE_MODEL",
        "LOREGARDEN_CLAUDE_EFFORT",
        "LOREGARDEN_CURSOR_EFFORT",
        "LOREGARDEN_CURSOR_AGENT_ARGS",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompt.md").write_text("probe")
    return root


def _workspace(repo: Path, **fields) -> Workspace:
    return Workspace(slug="tiers", name="tiers", repo_path=str(repo), **fields)


def _invocation(repo: Path, workspace: Workspace, *, adapter: str, agent_model: str):
    """`adapter` is the harness already selected for the turn.

    Since the merge with `integration/lg-milestone-that-491` it is the resolved
    harness (chat callers resolve first) rather than an input to resolving it,
    so an empty one is what asks the workspace — which is how the tests below
    put the turn on a provider the pin was not authored for.
    """
    return build_triage_invocation(
        agent_id="repair",
        adapter=adapter,
        prompt="probe",
        prompt_file=repo / "prompt.md",
        skill_name="",
        workspace_root=repo,
        workspace=workspace,
        agent_model=agent_model,
        stream_json=True,
    )


def _model_flag(argv: list[str]) -> str:
    return argv[argv.index("--model") + 1] if "--model" in argv else ""


# --- R1's gate: a pin belongs to the provider it was authored for ---------------


def test_an_agent_pin_is_dropped_on_a_turn_the_workspace_moved_to_cursor(repo: Path):
    """`adapter_model_pins_apply` is half of R1, and the half the happy path
    cannot fail on.

    The agent is pinned to `sonnet` — a claude model id, which is what every
    remaining `default_model` is. The workspace switched the provider to cursor,
    so the pin does not belong to this run's namespace and the turn takes the
    workspace's own cursor model. `sonnet` handed to `cursor-agent --model` is a
    turn that cannot start, and it would be this ticket's own defect inverted:
    a model nobody chose, arrived at by threading a tier without gating it.
    """
    workspace = _workspace(repo, cli_adapter="cursor", cursor_model=CURSOR_PIN)

    invocation = _invocation(repo, workspace, adapter="", agent_model="sonnet")

    assert invocation.adapter == "cursor"
    assert "sonnet" not in _model_flag(invocation.argv), (
        "a claude-authored pin must not be forwarded to cursor; gate the agent "
        "tier through adapter_model_pins_apply, as resolve_cli_invocation does"
    )
    assert CURSOR_PIN in _model_flag(invocation.argv)
    assert CURSOR_PIN in invocation.model, (
        "and the invocation must not claim to have run on the dropped pin"
    )


def test_an_agent_pin_still_applies_on_the_provider_it_was_authored_for(repo: Path):
    """The gate is not a blanket refusal: the pin's provider and the selected
    one agree here, so the pin is this run's namespace and must reach argv —
    resolved from the workspace rather than handed in as `adapter`, which is the
    arrangement a merge turn actually runs under.

    Without this, satisfying the test above by never passing the tier at all
    would read as green, which is the defect this ticket is about.
    """
    workspace = _workspace(repo, cli_adapter="claude", claude_model=WORKSPACE_CLAUDE_MODEL)

    invocation = _invocation(repo, workspace, adapter="", agent_model="sonnet")

    assert invocation.adapter == "claude"
    assert _model_flag(invocation.argv) == "sonnet"


# --- the tiers above the new one are unchanged ----------------------------------


@pytest.mark.parametrize("env_var", ["LOREGARDEN_CLAUDE_MODEL", "LOREGARDEN_TRIAGE_CLAUDE_MODEL"])
def test_the_env_tier_still_outranks_the_agent_pin(repo: Path, monkeypatch, env_var: str):
    """`resolve_model_for_adapter` ranks env above every pin, and
    `claude_triage_invocation` puts `LOREGARDEN_TRIAGE_CLAUDE_MODEL` above even
    that. Arming the agent tier must not reorder the chain.

    This is also what keeps the AC7 detector honest: its predicate is
    deliberately not "the recorded model disagrees with the pin", because an
    operator holding this env var is a correct run that would read as a defect.
    """
    monkeypatch.setenv(env_var, "env-pinned-model")
    workspace = _workspace(repo, claude_model=WORKSPACE_CLAUDE_MODEL)

    invocation = _invocation(repo, workspace, adapter="claude", agent_model="sonnet")

    assert _model_flag(invocation.argv) == "env-pinned-model"
    assert invocation.model == "env-pinned-model", (
        "the invocation records what argv carries, whichever tier won"
    )


def test_an_unpinned_turn_with_no_workspace_model_records_its_own_fallback(repo: Path):
    """`claude_triage_invocation` falls back to a default of its own *after* the
    resolver, so an invocation that reported the resolver's empty answer would
    put NULL in `agent_runs.model` for a turn that ran on that default.

    `record_usage` writes `invocation.model` as fact. "Nothing was pinned" and
    "the builder pinned its default itself" are different claims.
    """
    workspace = _workspace(repo, claude_model="")

    invocation = _invocation(repo, workspace, adapter="claude", agent_model="")

    assert invocation.model == _model_flag(invocation.argv)
    assert invocation.model, "argv carries a model, so the invocation knows one"


# --- R3 on the cursor branch, and the effort pin beside the model ---------------


def test_the_cursor_one_shot_invocation_reports_a_model_too(repo: Path):
    """R3 names the cursor branch as well as claude, and for the same reason:
    `record_usage`'s fallback is `invocation.model`, so a branch that leaves it
    empty records nothing for every turn whose CLI reported no usage event.

    What argv carries here is `apply_cursor_effort(model, effort)` — cursor has
    no `--effort` flag and folds the level into the id — so this asserts the
    model is identifiable in both places rather than pinning the bracket form,
    which is a transport detail and not the recorded fact.

    The model is the workspace's, not the agent's: a claude-authored pin is
    dropped on a cursor turn by the test above. A cursor run's row still needs
    to say what it ran on.
    """
    workspace = _workspace(repo, cursor_model=CURSOR_PIN, cursor_effort="high")

    invocation = _invocation(repo, workspace, adapter="cursor", agent_model="sonnet")

    assert CURSOR_PIN in _model_flag(invocation.argv)
    assert CURSOR_PIN in invocation.model, (
        "a cursor merge turn's run row needs a model as much as a claude one"
    )
    assert invocation.effort == "high"


def test_a_claude_one_shot_invocation_reports_the_effort_argv_carries(repo: Path):
    """`record_usage` reads `invocation.effort` into `agent_runs.effort` with the
    same fallback rule as the model, and `--effort` is already in argv. Half of
    R3 done is a row that can say which model it ran on but not at what cost."""
    workspace = _workspace(repo, claude_model=WORKSPACE_CLAUDE_MODEL, claude_effort="high")

    invocation = _invocation(repo, workspace, adapter="claude", agent_model="sonnet")

    assert invocation.argv[invocation.argv.index("--effort") + 1] == "high"
    assert invocation.effort == "high"
