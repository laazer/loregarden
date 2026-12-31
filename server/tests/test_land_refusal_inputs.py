"""A refused landing stands only while every input its verification read is unchanged.

A refusal used to stand "until a tip moves". Each other input that could change
the verdict was found when it stranded a ticket: a corrected fix-coverage record
(lg-carry-product-831), then a fixed tree preparation and a rewritten worktree
setup (lor-what-new-60, landed only after an empty commit moved its branch).
These generate the inputs rather than list the incidents: one refusal, then each
input changed alone. Each change earns one more attempt; nothing changed earns
none; and a refusal that cannot say what it ran against never stands.
"""

from __future__ import annotations

import ast
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest
from loregarden.models.domain import Artifact, ArtifactKind, TicketState, WorkItemType
from loregarden.services import land_verify_inputs
from loregarden.services.invariant_registry import REFUSED_LANDINGS_WAIT_FOR_A_CHANGE
from loregarden.services.land_ticket import land_ticket, landing_would_succeed
from loregarden.services.land_verify_inputs import ENVIRONMENT_MODULES
from loregarden.services.toolchain_links import ManifestListingFailed
from loregarden.services.worktree_environment import WorktreeSetupStep, dump_setup_steps
from sqlmodel import Session
from tests.land_receipt_helpers import FAILING_SUITE, Landing, build, configure, content, receipts
from tests.worktree_helpers import at_terminal_stage, commit_on

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="refused")
def refused_fixture(session, tmp_path) -> Landing:
    """A bug whose landing the suite refused, with a tracked lockfile in the primary checkout.

    A bug so the fix-coverage record is one of the inputs its landing reads;
    the lockfile so the primary checkout's install is one too. Built here, not
    in a test body, so a setup that breaks is an error rather than a verdict.
    """
    landing = build(session, tmp_path, "refused", commands=[FAILING_SUITE])
    commit_on(landing.repo, "main", "package-lock.json", '{"v": 1}\n')
    landing.ticket.work_item_type = WorkItemType.BUG
    session.add(landing.ticket)
    session.commit()
    # Arm nothing else: the person-facing block is what these read, and a
    # FAILED verdict would otherwise arm a repair turn.
    configure(
        session, landing.ticket, land_verify_commands=[FAILING_SUITE], auto_resolve_conflicts=False
    )
    result = land_ticket(session, landing.ticket, landing.workspace)
    assert not result.ok and len(receipts(session, landing.ticket)) == 1, "the suite refused it"
    assert content(receipts(session, landing.ticket)[0])["inputs"], (
        "the refusal recorded its inputs"
    )
    landing.ticket.state = TicketState.IN_PROGRESS
    session.add(landing.ticket)
    session.commit()
    at_terminal_stage(session, landing.ticket)
    return landing


def _retried(session: Session, landing: Landing) -> bool:
    return landing_would_succeed(session, landing.ticket, landing.workspace)


def _change_commands(session, landing, monkeypatch, tmp_path):
    configure(
        session,
        landing.ticket,
        land_verify_commands=[FAILING_SUITE.replace("case_0", "case_1")],
        auto_resolve_conflicts=False,
    )


def _change_fix_coverage(session, landing, monkeypatch, tmp_path):
    session.add(
        Artifact(
            ticket_id=landing.ticket.id,
            kind=ArtifactKind.FIX_COVERAGE,
            title="Fix coverage",
            content_json=json.dumps({"prevention": "server/tests/test_x.py::test_real"}),
        )
    )
    session.commit()


def _change_setup(session, landing, monkeypatch, tmp_path):
    landing.workspace.worktree_setup_json = dump_setup_steps(
        [WorktreeSetupStep(command=("python3", "-c", "pass"))]
    )
    session.add(landing.workspace)
    session.commit()


def _change_code(session, landing, monkeypatch, tmp_path):
    monkeypatch.setattr(land_verify_inputs, "environment_code", lambda: "a different preparation")


def _change_parent_install(session, landing, monkeypatch, tmp_path):
    installed = landing.repo / "node_modules"
    installed.mkdir()
    (installed / ".package-lock.json").write_text('{"installed": 1}\n')


def _change_tools(session, landing, monkeypatch, tmp_path):
    bin_dir = tmp_path / "newer-tools"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text("#!/bin/sh\n")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


CHANGES: dict[str, Callable] = {
    "commands": _change_commands,
    "fix_coverage": _change_fix_coverage,
    "setup": _change_setup,
    "code": _change_code,
    "parent": _change_parent_install,
    "tools": _change_tools,
}


def test_every_input_a_refusal_records_has_a_change_below(session, refused):
    recorded = set(content(receipts(session, refused.ticket)[0])["input_parts"])
    assert recorded == set(CHANGES), "an input was added to the digest with no test changing it"


def test_a_refusal_stands_while_nothing_it_ran_on_has_changed(session, refused):
    assert not _retried(session, refused)
    assert not land_ticket(session, refused.ticket, refused.workspace).ok
    assert len(receipts(session, refused.ticket)) == 1, "the suite ran again on the same inputs"


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_any_one_input_changed_earns_the_landing_another_attempt(
    session, refused, monkeypatch, tmp_path, change
):
    CHANGES[change](session, refused, monkeypatch, tmp_path)

    assert _retried(session, refused), f"a changed {change} left the refusal standing"
    receipt = content(receipts(session, refused.ticket)[0])
    assert change in receipt["input_parts"], "the receipt names the part that moved"


def test_a_refusal_that_recorded_no_inputs_does_not_stand(session, refused):
    # Every receipt before 2026-12-22: nothing says what it ran against, so
    # nothing vouches that the same landing would refuse again.
    (receipt,) = receipts(session, refused.ticket)
    body = content(receipt)
    body.pop("inputs")
    body.pop("input_parts")
    receipt.content_json = json.dumps(body)
    session.add(receipt)
    session.commit()

    assert _retried(session, refused)


def test_an_input_that_cannot_be_read_never_matches(session, refused, monkeypatch, caplog):
    def unreadable(_tree):
        raise ManifestListingFailed("git could not list the tree")

    monkeypatch.setattr(land_verify_inputs, "tracked_manifests", unreadable)
    # Refused again while the input cannot be read: the receipt records it as
    # unreadable, and the next read is unreadable too. Two unreadable reads are
    # not the same input, so the refusal still must not stand.
    assert not land_ticket(session, refused.ticket, refused.workspace).ok
    assert len(receipts(session, refused.ticket)) == 2
    refused.ticket.state = TicketState.IN_PROGRESS
    session.add(refused.ticket)
    session.commit()
    at_terminal_stage(session, refused.ticket)

    assert _retried(session, refused), "a refusal stood on an input nobody read"
    assert "could not be read" in caplog.text


#: Imports of an environment module that do not shape the verified tree or
#: its command's environment, and why. Everything else it imports from
#: loregarden is in `ENVIRONMENT_MODULES`.
NOT_INPUTS = {
    "loregarden.models": "data definitions; a changed column is a migration, not a tree",
    "loregarden.core": "timestamps and settings plumbing; the tree reads none of it",
    "loregarden.services.land_verify_inputs": "computes the digest; changes nothing it digests",
    "loregarden.services.artifact_service": "the inline excerpt limit of a block message",
    "loregarden.services.branch_names": "the branch name; the tips are compared directly",
    "loregarden.services.target_branch": "the target name; the tips are compared directly",
    "loregarden.services.workspace_paths": "where the repository is; its tips are compared",
    "loregarden.services.temp_holders": "where the throwaway tree is held, not what it holds",
    "loregarden.services.tree_fix_section": "its output, the fix-coverage text, is an input",
    "loregarden.services.git.git_automation_config": (
        "its output, the commands and footprint, is an input"
    ),
    "loregarden.services.land_verify_checkouts": "the holder directory's prefix",
    "loregarden.services.land_verify_label": "a transition label for the lease",
    "loregarden.services.gates.gate_runner": "ANSI stripping and an exit-code constant",
    "loregarden.services.gates.gate_capacity": (
        "the lease; the footprint it grants is an input, and a lease not had is UNAVAILABLE"
    ),
    "loregarden.services.capacity.capacity_line": "keeps the orchestration's lease alive",
    "loregarden.services.capacity.capacity_progress": "progress reporting for the lease",
    "loregarden.services.capacity.time_extension": (
        "how long a run past its limit may go on; one stopped by it is UNAVAILABLE"
    ),
    "loregarden.services.signal_relay": "an exit-code constant",
    "loregarden.services.capacity.docker_capacity": "docker weights for the lease",
    "loregarden.services.capacity.host_pressure": "a host load sample for the lease",
    "loregarden.services.capacity.docker_leases": "the lease's reservation type",
}


def _imports(module: str) -> set[str]:
    path = PACKAGE.joinpath(*module.split(".")[1:]).with_suffix(".py")
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("loregarden")
        ):
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.startswith("loregarden"))
    return found


def _decided(module: str) -> bool:
    return module in ENVIRONMENT_MODULES or any(
        module == name or module.startswith(f"{name}.") for name in NOT_INPUTS
    )


def test_every_module_that_shapes_the_verified_tree_is_digested_or_says_why_not():
    imported = {name for module in ENVIRONMENT_MODULES for name in _imports(module)}
    # Control: the scan reads imports at all, and sees the ones it exists for.
    assert "loregarden.services.tree_preparation" in imported
    assert len(imported) >= 15, imported

    undecided = sorted(name for name in imported if not _decided(name))
    assert not undecided, (
        f"{undecided} are imported by a module whose code decides what a verified tree "
        "holds: add each to land_verify_inputs.ENVIRONMENT_MODULES, or to NOT_INPUTS here "
        "with the reason it cannot change a verdict"
    )
    stale = sorted(
        name
        for name in NOT_INPUTS
        if not any(found == name or found.startswith(f"{name}.") for found in imported)
    )
    assert not stale, f"{stale} are no longer imported; take them out of NOT_INPUTS"


def test_a_retry_after_an_input_changed_is_not_reported_as_a_rerun(
    session, refused, monkeypatch, tmp_path
):
    # The detector holds the guard to the same rule: a second refusal at the
    # same tips is a rerun only if its inputs were the same too.
    _change_setup(session, refused, monkeypatch, tmp_path)
    configure(
        session, refused.ticket, land_verify_commands=[FAILING_SUITE], auto_resolve_conflicts=False
    )

    assert not land_ticket(session, refused.ticket, refused.workspace).ok
    assert len(receipts(session, refused.ticket)) == 2, "the changed setup earned a run"
    refused.ticket.state = TicketState.BLOCKED
    session.add(refused.ticket)
    session.commit()
    assert REFUSED_LANDINGS_WAIT_FOR_A_CHANGE.detect(session) == []


#: A verify command whose runner is absent: it exits 1, and no test runs.
NEVER_STARTS = "python3 -m loregarden_no_such_runner_2758"


@pytest.mark.parametrize(
    ("command", "verdict"),
    [(FAILING_SUITE, "The tests failed: "), (NEVER_STARTS, "The tests never ran: ")],
)
def test_a_standing_refusal_says_which_verdict_stands(session, tmp_path, command, verdict):
    # lg-build-verification-2758: the operator reading the block must not be
    # told a suite that never ran had failed.
    landing = build(session, tmp_path, "standing", commands=[command])
    configure(session, landing.ticket, land_verify_commands=[command], auto_resolve_conflicts=False)
    assert not land_ticket(session, landing.ticket, landing.workspace).ok
    assert len(receipts(session, landing.ticket)) == 1, "the first attempt ran"
    landing.ticket.state = TicketState.IN_PROGRESS
    session.add(landing.ticket)
    session.commit()
    at_terminal_stage(session, landing.ticket)

    again = land_ticket(session, landing.ticket, landing.workspace)

    assert len(receipts(session, landing.ticket)) == 1, "the refusal stood"
    assert again.detail.startswith(verdict), again.detail
