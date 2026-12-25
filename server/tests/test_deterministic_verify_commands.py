"""A command the verifier itself constructed as deterministic is never excused by host pressure.

lg-carry-product-3506, criterion 4. `land_verification._failed` reads
`sample_host()` and, at the limit, calls ANY non-zero exit UNAVAILABLE. That is
right for a test suite — wall-clock budgets really do go red on a loaded host —
and wrong for the fix-coverage proof, which is a ~1-second stdlib script that
reads files. At 14:20 on 2026-12-24 it turned cut 98586a06910a's deterministic
refusal into UNAVAILABLE, which strips `VerifyOutcome.agent_fixable` and makes
the failure unroutable to any repair turn (artifact
fe5e778d-c744-4385-a9d2-ee7f9ee3cdcb).

The exemption is keyed on a flag `_verify_in` passes down beside the command it
built, never on matching the command text: a guard keyed on how a fact was
rendered is this ticket's own inherited learning.
"""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.models.domain import GateOutcome, WorkItemType
from loregarden.services import land_verification
from loregarden.services.capacity.host_pressure import HostReading
from loregarden.services.land_verification import land_verifier
from sqlmodel import Session
from tests.stale_pointer_helpers import (
    PY_TEST_FILE,
    PY_TEST_NAME,
    make_repo_with_check,
    make_workspace,
    touch_something_unrelated,
)

#: The reading lg-carry-product-817's 14:20 cut was taken at: every core busy.
SATURATED = HostReading(memory_available_pct=60.0, load_per_cpu=16.3, cpu_busy_fraction=1.0)

#: A suite that goes red, and one whose *text* names the proof script while being
#: an ordinary suite. The second is the mutation killer: a guard that matched on
#: the command string would exempt it.
FAILING_SUITE = "python3 -c 'import sys; print(\"FAILED tests/test_x.py::test_y\"); sys.exit(1)'"
FAILING_SUITE_NAMED_LIKE_THE_PROOF = (
    'python3 -c \'import sys; print("FAILED .github/scripts/pr_fix_coverage_check.py"); '
    "sys.exit(1)'"
)

SLOW = (
    "it drives a real landing — a detached worktree cut at the candidate, the tree's "
    "environments prepared in it and the real pr_fix_coverage_check run over the "
    "assembled body; a faster version would have to replace the very path the "
    "criterion is about"
)

GOOD_REF = f"{PY_TEST_FILE}::{PY_TEST_NAME}"
MISSING_REF = f"{PY_TEST_FILE}::test_a_name_nobody_wrote"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(scope="module", autouse=True)
def _warm_the_template(tmp_path_factory):
    make_repo_with_check(tmp_path_factory.mktemp("warm"))


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo_with_check(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "deterministic-verify")


def _verdict(session, workspace, repo, *, prevention: str, suite: str):
    """One bug's own landing, verified with ``suite`` configured, host saturated."""
    import json

    from tests.stale_pointer_helpers import landing_candidate

    ticket, candidate = landing_candidate(
        session,
        workspace,
        repo,
        "lg-host-1",
        touch_something_unrelated,
        kind=WorkItemType.BUG,
        prevention=prevention,
    )
    ticket.git_automation_json = json.dumps({"land_verify_commands": [suite]})
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    with mock.patch.object(land_verification, "sample_host", return_value=SATURATED):
        return land_verifier(session, ticket, workspace)(candidate)


@pytest.mark.slow(reason=SLOW)
def test_a_failing_fix_coverage_proof_at_the_hosts_limit_is_failed_and_agent_fixable(
    session, workspace, repo
):
    """The proof reads files and exits 1. A busy host is no excuse for that exit,
    and UNAVAILABLE would strip the one property a repair turn needs."""
    verdict = _verdict(
        session,
        workspace,
        repo,
        prevention=MISSING_REF,
        suite="python3 -c 'print(\"1 passed\")'",
    )

    assert not verdict.ok
    assert verdict.outcome is GateOutcome.FAILED, (
        "a deterministic script's red says something about the code whatever the host read"
    )
    assert verdict.agent_fixable, "so the owning ticket's repair turn can take it"
    assert "pr_fix_coverage_check.py" in verdict.command
    assert "test_a_name_nobody_wrote" in verdict.output


@pytest.mark.slow(reason=SLOW)
def test_a_failing_suite_command_at_the_hosts_limit_is_still_unavailable(session, workspace, repo):
    """The existing behaviour, which must not regress: a suite genuinely can be
    made red by a loaded host, so its red still routes to a person."""
    verdict = _verdict(session, workspace, repo, prevention=GOOD_REF, suite=FAILING_SUITE)

    assert not verdict.ok, "nothing unverified lands, whatever the host was doing"
    assert verdict.outcome is GateOutcome.UNAVAILABLE
    assert not verdict.agent_fixable
    assert "load 16.30 per cpu" in verdict.detail, "and it says what the host read"


@pytest.mark.slow(reason=SLOW)
def test_the_exemption_is_keyed_on_the_flag_not_on_the_command_text(session, workspace, repo):
    """The mutation this kills: `if "pr_fix_coverage_check.py" in command`.

    A configured suite whose output or argv happens to name the proof script is
    still an ordinary suite, and still earns the host-pressure excuse. A guard
    keyed on the rendering rather than on the fact is the recurring error in this
    ticket's own inherited learning.
    """
    verdict = _verdict(
        session,
        workspace,
        repo,
        prevention=GOOD_REF,
        suite=FAILING_SUITE_NAMED_LIKE_THE_PROOF,
    )

    assert verdict.outcome is GateOutcome.UNAVAILABLE, (
        "the exemption follows the flag the verifier set, not the words in the command"
    )


def test_run_verify_command_defaults_to_the_host_pressure_excuse(tmp_path):
    """The flag's default. A caller that does not set it gets today's behaviour,
    so no other verify command loses the excuse by accident (out of scope,
    explicitly: 'Exempting any verify command other than the proof')."""
    with mock.patch.object(land_verification, "sample_host", return_value=SATURATED):
        outcome = land_verification.run_verify_command(
            FAILING_SUITE,
            tmp_path,
            footprint=land_verification.DockerFootprint.NONE,
        )

    assert outcome.outcome is GateOutcome.UNAVAILABLE
