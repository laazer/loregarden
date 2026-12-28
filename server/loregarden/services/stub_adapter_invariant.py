"""No workspace runs its stages on the local stub unless someone pinned it there.

`CliAdapter.LOCAL` is `agents.executors.local_runner`: a deterministic target for
tests that runs no model and reports `pass` at confidence 1.0. When it was the
process default (`settings.cli_adapter`), #1035 removed the agent tier above it,
and every workspace with no provider pin fell through to it. Every stage there
then "passed" in about a second with no change: lmkr-execution-leaves-13 spent
its landing repair budget on two such turns (lg-protocol-executors-2843).

So a live workspace whose adapter resolves to the stub from the process tier,
with no env, ticket or workspace pin naming it, is the defect coming back.
Reported, not repaired: which real harness a workspace should use is the
operator's choice.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import InvariantReentry, Workspace
from loregarden.models.domain.enums import CliAdapter
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.cli_settings import adapter_pin_source, resolve_effective_adapter
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session

#: `adapter_pin_source`'s name for the last tier, settings.cli_adapter.
_PROCESS_TIER = "process"


def workspaces_on_an_unpinned_stub(session: Session) -> list[Workspace]:
    """Live workspaces whose runs would reach the stub with nobody having chosen it."""
    return [
        workspace
        for workspace in active_workspaces(session)
        if adapter_pin_source(workspace=workspace) == _PROCESS_TIER
        and resolve_effective_adapter(workspace=workspace) == CliAdapter.LOCAL
    ]


def _detect(session: Session) -> list[Violation]:
    """`entered_at` is None: the state is a resolution, not a row anyone wrote,
    so it is dated by the pass that sees it."""
    return [
        Violation(
            subject_id=workspace.id,
            ticket_id=None,
            entered_at=None,
            detail=(
                f"workspace '{workspace.slug}' has no provider pinned and the process "
                "default is the local stub: its stages would pass without running a model"
            ),
        )
        for workspace in workspaces_on_an_unpinned_stub(session)
    ]


NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB = Invariant(
    name="no_workspace_runs_on_an_unpinned_stub",
    ticket="lg-protocol-executors-2843",
    statement=(
        "no live workspace resolves its agent adapter to the local stub without an env, "
        "ticket or workspace pin"
    ),
    detect=_detect,
    repair=None,
    unrepaired_action=(
        "pin the workspace's provider (workspace runtime settings), or set "
        "LOREGARDEN_CLI_ADAPTER to a real harness"
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 1),
    prevented_by=(
        "server/tests/test_stub_adapter_default.py::"
        "test_a_workspace_with_no_provider_resolves_to_a_real_harness"
    ),
)
