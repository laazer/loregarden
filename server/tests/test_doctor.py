"""Environment checks, against real repositories rather than mocked git.

Each check exists because the trap it names cost a real run, so each one is
exercised by reproducing that trap in a throwaway repo — a mocked `core.bare`
would prove only that the mock works.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    DoctorCheck,
    DoctorStatus,
    PortabilityState,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.services import doctor
from loregarden.services.doctor import (
    CHECKS,
    DISPATCH_PREFLIGHT_CHECKS,
    check_backend_reload_sentinel,
    check_gh_account,
    check_git_core_bare,
    check_git_env_leak,
    check_repo_has_commit,
    portability_state,
    preflight_run,
    preflight_summary,
    run_checks,
)
from loregarden.services.git.git_subprocess import GH_USER_ENV, GhAccountUnavailable, GhLogin
from loregarden.services.preflight_ledger import PreflightLedger
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT
from tests.worktree_helpers import git, make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


# -- individual checks --------------------------------------------------------


def test_core_bare_on_a_working_checkout_fails(session, workspace, repo):
    """The trap: every work-tree operation afterwards dies with an exit-128
    checkout error naming a path that is perfectly fine."""
    git(repo, "config", "--local", "core.bare", "true")

    finding = check_git_core_bare(session, workspace, repo)

    assert finding.status is DoctorStatus.FAIL
    assert "core.bare false" in finding.remediation


def test_a_normal_checkout_passes_the_bare_check(session, workspace, repo):
    finding = check_git_core_bare(session, workspace, repo)

    assert finding.status is DoctorStatus.PASS
    assert finding.remediation == ""


def test_a_leaked_git_dir_fails_and_names_the_variables(session, workspace, repo, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))

    finding = check_git_env_leak(session, workspace, repo)

    assert finding.status is DoctorStatus.FAIL
    assert "GIT_DIR" in finding.finding
    assert "GIT_DIR" in finding.remediation


def test_a_clean_environment_passes_the_leak_check(session, workspace, repo, monkeypatch):
    for name in ("GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)

    assert check_git_env_leak(session, workspace, repo).status is DoctorStatus.PASS


def test_a_repo_with_no_commit_fails(session, workspace, tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    git(fresh, "init", "-q", "-b", "main")

    finding = check_repo_has_commit(session, workspace, fresh)

    assert finding.status is DoctorStatus.FAIL


def test_a_directory_that_is_not_a_repo_fails_the_commit_check(session, workspace, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()

    assert check_repo_has_commit(session, workspace, plain).status is DoctorStatus.FAIL


def test_a_workspace_without_a_server_tree_skips_the_sentinel(session, workspace, repo):
    """The sentinel is a loregarden dev-loop convention. A workspace without one
    is not broken, and the check must not invent a finding for it."""
    finding = check_backend_reload_sentinel(session, workspace, repo)

    assert finding.status is DoctorStatus.PASS
    assert "not applicable" in finding.finding


def test_a_source_newer_than_the_sentinel_warns(session, workspace, repo):
    server = repo / "server"
    server.mkdir()
    (server / ".self-improve-restart").touch()
    source = server / "late.py"
    source.write_text("x = 1\n", encoding="utf-8")
    os.utime(source, (10**9, 10**9 + 500))
    os.utime(server / ".self-improve-restart", (10**9, 10**9))

    finding = check_backend_reload_sentinel(session, workspace, repo)

    # WARN, not FAIL: it only bites when a dev server is up, and that is not this
    # code's business to know.
    assert finding.status is DoctorStatus.WARN
    assert "late.py" in finding.finding


def test_a_sentinel_newer_than_every_source_passes(session, workspace, repo):
    server = repo / "server"
    server.mkdir()
    (server / "early.py").write_text("x = 1\n", encoding="utf-8")
    os.utime(server / "early.py", (10**9, 10**9))
    sentinel = server / ".self-improve-restart"
    sentinel.touch()
    os.utime(sentinel, (10**9 + 500, 10**9 + 500))

    assert check_backend_reload_sentinel(session, workspace, repo).status is DoctorStatus.PASS


# -- portability --------------------------------------------------------------


def test_a_repo_with_no_upstream_is_local_only(repo):
    assert portability_state(repo) is PortabilityState.LOCAL_ONLY


def test_a_branch_level_with_its_upstream_is_remote_ready(repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")

    assert portability_state(repo) is PortabilityState.REMOTE_READY


def test_an_unpushed_commit_is_push_required(repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    (repo / "local.txt").write_text("local\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "local only")

    assert portability_state(repo) is PortabilityState.PUSH_REQUIRED


def test_a_rewritten_history_is_remote_diverged(repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    (repo / "theirs.txt").write_text("theirs\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "theirs")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    (repo / "ours.txt").write_text("ours\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "ours")

    assert portability_state(repo) is PortabilityState.REMOTE_DIVERGED


def test_portability_never_fetches(repo, tmp_path):
    """A diagnostic that touches the network answers a different question each
    time it runs. Point the remote at nothing and the check must still answer."""
    git(repo, "remote", "add", "origin", str(tmp_path / "does-not-exist.git"))

    assert portability_state(repo) is PortabilityState.LOCAL_ONLY


# -- the registry -------------------------------------------------------------


def test_every_check_id_has_an_implementation():
    assert set(CHECKS) == set(DoctorCheck)


def test_the_preflight_subset_is_small_and_all_registered():
    """A doctor that adds a second to every dispatch gets turned off."""
    assert set(DISPATCH_PREFLIGHT_CHECKS) <= set(CHECKS)
    assert len(DISPATCH_PREFLIGHT_CHECKS) < len(CHECKS)


def test_running_a_subset_runs_only_that_subset(session, workspace, repo):
    findings = run_checks(session, workspace, repo, checks=DISPATCH_PREFLIGHT_CHECKS)

    assert [f.check for f in findings] == list(DISPATCH_PREFLIGHT_CHECKS)


def test_a_check_that_raises_becomes_one_failure_and_the_rest_still_run(
    session, workspace, repo, monkeypatch
):
    """Reporting six results and one broken check beats reporting a traceback."""

    def explode(session, workspace, repo_root):
        raise RuntimeError("boom")

    monkeypatch.setitem(CHECKS, DoctorCheck.GIT_CORE_BARE, explode)

    findings = run_checks(session, workspace, repo)

    assert len(findings) == len(CHECKS)
    broken = next(f for f in findings if f.check is DoctorCheck.GIT_CORE_BARE)
    assert broken.status is DoctorStatus.FAIL
    assert "RuntimeError" in broken.finding


def test_checks_do_not_write_to_the_repository(session, workspace, repo):
    """A diagnostic that changes what it is diagnosing is not one."""
    before = sorted(p.relative_to(repo) for p in repo.rglob("*") if ".git" not in p.parts)

    run_checks(session, workspace, repo)

    after = sorted(p.relative_to(repo) for p in repo.rglob("*") if ".git" not in p.parts)
    assert before == after
    assert git(repo, "status", "--porcelain").stdout == ""


def test_the_one_check_that_writes_leaves_the_git_directory_as_it_found_it(
    session, workspace, repo
):
    """The exception, asserted rather than excluded.

    `check_git_writable` has to write: `os.access` reports the mode bits, and the
    failure it exists to catch is a sandbox that denies the write while the bits
    still allow it. So the invariant it must hold is not "never writes" but
    "leaves nothing behind" — and the test above cannot say so, because it
    excludes `.git` from its comparison and `git status` never reports anything
    inside it. Asserted here directly, or the probe could leak forever unseen.
    """
    git_dir = repo / ".git"
    before = sorted(p.relative_to(git_dir) for p in git_dir.rglob("*"))

    run_checks(session, workspace, repo)

    after = sorted(p.relative_to(git_dir) for p in git_dir.rglob("*"))
    assert after == before
    assert not list(git_dir.glob(".loregarden-write-probe*"))


def test_no_finding_leaks_a_credential_value(session, workspace, repo, monkeypatch):
    """Presence is the answer; the value is never read back out."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-secret-do-not-print")

    findings = run_checks(session, workspace, repo)

    assert all("sk-secret-do-not-print" not in f.model_dump_json() for f in findings)


def test_an_empty_database_warns_rather_than_passing(session, workspace, repo, monkeypatch):
    """The worktree trap: ticket queries answer a silent zero, which reads as
    "no such ticket" rather than "wrong database"."""
    monkeypatch.setattr(doctor, "resolved_database_path", lambda: Path(__file__))

    finding = doctor.check_db_resolution(session, workspace, repo)

    assert finding.status is DoctorStatus.WARN
    assert "LOREGARDEN_REPO_ROOT" in finding.remediation


def test_a_populated_database_passes(session, workspace, repo, monkeypatch):
    monkeypatch.setattr(doctor, "resolved_database_path", lambda: Path(__file__))
    session.add(Ticket(external_id="t1", workspace_id=workspace.id, title="demo"))
    session.commit()

    assert doctor.check_db_resolution(session, workspace, repo).status is DoctorStatus.PASS


# -- the preflight ------------------------------------------------------------


def _run(session, workspace, ticket) -> AgentRun:
    run = AgentRun(
        run_code="r-preflight",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        stage_key=ticket.workflow_stage_key,
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def test_a_healthy_preflight_records_no_failures(session, workspace, repo, monkeypatch):
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)
    ticket = Ticket(external_id="t1", workspace_id=workspace.id, title="demo")
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    run = _run(session, workspace, ticket)

    findings = preflight_run(session, run, workspace, repo, ledger=PreflightLedger())

    assert all(f.status is not DoctorStatus.FAIL for f in findings)
    session.refresh(run)
    assert json.loads(run.start_preflight_failures_json) == []


def test_the_preflight_records_which_checks_failed(session, workspace, repo):
    git(repo, "config", "--local", "core.bare", "true")
    ticket = Ticket(external_id="t1", workspace_id=workspace.id, title="demo")
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    run = _run(session, workspace, ticket)

    preflight_run(session, run, workspace, repo, ledger=PreflightLedger())

    session.refresh(run)
    assert json.loads(run.start_preflight_failures_json) == [DoctorCheck.GIT_CORE_BARE.value]


def test_the_preflight_runs_only_the_fast_subset(session, workspace, repo, monkeypatch):
    """A doctor that adds a second to every dispatch gets turned off. The
    informational checks — portability, the reload sentinel — must not run here."""
    ran: list[DoctorCheck] = []
    for check_id, original in list(CHECKS.items()):

        def spy(session, workspace, repo_root, _check=check_id, _original=original):
            ran.append(_check)
            return _original(session, workspace, repo_root)

        monkeypatch.setitem(CHECKS, check_id, spy)

    ticket = Ticket(external_id="t1", workspace_id=workspace.id, title="demo")
    session.add(ticket)
    session.commit()
    session.refresh(ticket)

    preflight_run(
        session, _run(session, workspace, ticket), workspace, repo, ledger=PreflightLedger()
    )

    assert ran == list(DISPATCH_PREFLIGHT_CHECKS)
    assert DoctorCheck.GIT_PORTABILITY not in ran


def test_the_summary_carries_the_remediation_not_just_the_diagnosis(session, workspace, repo):
    """The remediation is the part that otherwise lives only in someone's memory."""
    git(repo, "config", "--local", "core.bare", "true")
    findings = run_checks(session, workspace, repo, checks=DISPATCH_PREFLIGHT_CHECKS)

    summary = preflight_summary(findings)

    assert "core.bare false" in summary
    # Approving is not a fix, and must not read as one.
    assert "does not fix" in summary


# -- gh account ---------------------------------------------------------------

_TWO_ACCOUNTS = [
    GhLogin(login="whjake", active=True, state="success"),
    GhLogin(login="laazer", active=False, state="success"),
]


def _gh_account_finding(session, workspace, repo, logins):
    with mock.patch("loregarden.services.doctor.gh_logins", return_value=logins):
        return check_gh_account(session, workspace, repo)


def test_several_accounts_and_none_configured_warns_naming_the_active_one(session, workspace, repo):
    finding = _gh_account_finding(session, workspace, repo, _TWO_ACCOUNTS)

    assert finding.status is DoctorStatus.WARN
    assert "whjake" in finding.finding
    assert GH_USER_ENV in finding.remediation


def test_one_account_and_none_configured_passes(session, workspace, repo):
    finding = _gh_account_finding(session, workspace, repo, _TWO_ACCOUNTS[:1])

    assert finding.status is DoctorStatus.PASS


def test_a_configured_account_that_is_signed_in_passes(session, workspace, repo, monkeypatch):
    monkeypatch.setenv(GH_USER_ENV, "laazer")

    finding = _gh_account_finding(session, workspace, repo, _TWO_ACCOUNTS)

    assert finding.status is DoctorStatus.PASS
    assert "laazer" in finding.finding


def test_a_configured_account_that_is_not_signed_in_fails(session, workspace, repo, monkeypatch):
    monkeypatch.setenv(GH_USER_ENV, "laazer")
    signed_out = [GhLogin(login="laazer", active=False, state="error"), _TWO_ACCOUNTS[0]]

    finding = _gh_account_finding(session, workspace, repo, signed_out)

    assert finding.status is DoctorStatus.FAIL


def test_a_configured_account_with_no_gh_fails(session, workspace, repo, monkeypatch):
    monkeypatch.setenv(GH_USER_ENV, "laazer")
    with mock.patch(
        "loregarden.services.doctor.gh_logins", side_effect=GhAccountUnavailable("no gh")
    ):
        finding = check_gh_account(session, workspace, repo)

    assert finding.status is DoctorStatus.FAIL


# --------------------------------------------------------------------------
# The threshold audit (lg-code-knowledge-1354, AC5 and AC12)
#
# The audit is an operator-facing TEXT, not a pane, so its wording is the
# deliverable and is asserted here. Most of these tests build a `ThresholdAudit`
# and call the formatter directly: the formatter is pure, so the wording is
# pinned without a scan, and the two tests that need a real scan do a real scan.
#
# Every import of the modules implement has not written yet is FUNCTION-LOCAL.
# Weakness it avoids: a module-scope import of an unwritten module makes the
# whole of test_doctor.py uncollectable, taking the 49 pre-existing doctor tests
# down with it. These tests must fail on their own assertion, not deny the rest
# of the module its coverage. `test_generate_commands.py` uses the same pattern.
# --------------------------------------------------------------------------

GENERATOR_COMMAND = "python scripts/generate_threshold_docs.py"
STALE_TEST_ID = "server/tests/test_threshold_docs.py::test_generated_block_is_current"


def _audit(**overrides):
    """A healthy audit, so a test varies exactly one disposition."""
    from loregarden.services.thresholds.audit import ThresholdAudit
    from loregarden.services.thresholds.documents import ResolutionMode
    from loregarden.services.thresholds.scan import Tier2Class

    fields = {
        "documents_quoting": 19,
        "documents_resolving": 19,
        "tier1_examined": 24,
        "tier1_unresolved": (),
        "tier1_unenforced": 4,
        "tier2_not_evaluated": 7,
        "tier2_class_counts": dict.fromkeys(Tier2Class, 3),
        "mode_counts": dict.fromkeys(ResolutionMode, 0),
        "not_evaluated_documents": (),
        "single_digit_hole": 2,
        "fenced_block_hole": 5,
        "unreadable": (),
    }
    fields.update(overrides)
    return ThresholdAudit(**fields)


def _failure(index: int):
    from loregarden.models.domain.threshold_enums import ResolutionOutcome
    from loregarden.services.thresholds.audit import Tier1Failure

    return Tier1Failure(
        path="AGENTS.md",
        line=200 + index,
        key="SKILL_PROMPT_CAP",
        quoted=str(3000 + index),
        constant="3000",
        outcome=ResolutionOutcome.MISMATCHED,
    )


def test_threshold_audit_first_line_counts():
    """AC12 clause (c): four counts, plus the fifth the spec adds, on one line —
    and the resolving count never appears without the NOT_EVALUATED count beside
    it, so 'nothing checked this' cannot read as 'checked and fine'."""
    from loregarden.services.thresholds.audit import audit_finding

    finding = audit_finding(_audit())
    first = finding.finding.splitlines()[0]

    for count in ("19", "4", "7"):
        assert count in first, first
    assert "0" in first, first
    assert "not evaluated" in first.lower(), first
    assert "unenforced" in first.lower(), first


def test_the_resolving_count_is_never_published_without_the_not_evaluated_count():
    """Weakness: dropping the NOT_EVALUATED count when it is zero puts the
    audit back in the state AC12 clause (c) exists to prevent — on the one tree
    where a reader is most likely to trust it."""
    from loregarden.services.thresholds.audit import audit_finding

    for not_evaluated in (0, 7):
        first = audit_finding(_audit(tier2_not_evaluated=not_evaluated)).finding.splitlines()[0]
        assert "not evaluated" in first.lower(), (not_evaluated, first)
        assert str(not_evaluated) in first, (not_evaluated, first)


def test_threshold_audit_is_not_a_preflight_check():
    """AC12 clause (b): a preflight FAIL parks every stage in every workspace
    behind a hand-cleared approval, so one prose number out of step would halt
    the control plane. The docstring must say so and why."""
    assert DoctorCheck.THRESHOLD_AUDIT not in DISPATCH_PREFLIGHT_CHECKS
    docstring = doctor.check_threshold_audit.__doc__ or ""
    assert "DISPATCH_PREFLIGHT_CHECKS" in docstring
    assert "park" in docstring.lower()


def test_threshold_audit_is_registered_so_it_actually_runs():
    """Weakness: a check absent from `CHECKS` runs nowhere and every wording
    test above still passes."""
    assert DoctorCheck.THRESHOLD_AUDIT in CHECKS


def test_threshold_audit_remediation_is_populated():
    """AC12 clause (d): read off the model, not grepped, because `DoctorFinding`
    has no `extra=forbid` and silently drops an unknown key — which is how
    `check_studio_draft_drift` shipped a FAIL with no fix text
    (lg-code-knowledge-2809)."""
    from loregarden.services.thresholds.audit import audit_finding

    finding = audit_finding(_audit(tier1_unresolved=(_failure(1),), documents_resolving=18))

    assert finding.status is DoctorStatus.FAIL
    assert GENERATOR_COMMAND in finding.remediation
    assert STALE_TEST_ID in finding.remediation
    assert len(finding.remediation.splitlines()) == 1


def test_threshold_audit_fails_only_on_tier1_unresolved():
    """AC12 clause (f)."""
    from loregarden.services.thresholds.audit import audit_finding

    assert audit_finding(_audit()).status is DoctorStatus.PASS
    assert audit_finding(_audit(tier2_not_evaluated=99)).status is DoctorStatus.PASS
    assert audit_finding(_audit(tier1_unenforced=99)).status is DoctorStatus.PASS
    failing = audit_finding(_audit(tier1_unresolved=(_failure(1),)))
    assert failing.status is DoctorStatus.FAIL


def test_unenforced_alone_is_a_pass_not_a_fail():
    """AC4: an UNENFORCED quote is neither resolving nor unresolved. Weakness:
    folding it into the fail set is the shortcut that makes the honest third
    value unusable, and folding it into the resolving count hides it."""
    from loregarden.services.thresholds.audit import audit_finding

    finding = audit_finding(_audit(documents_resolving=0, tier1_unenforced=4))
    assert finding.status is DoctorStatus.PASS
    assert "4" in finding.finding


def test_unreadable_corpus_is_warn_not_pass():
    """AC12 clause (f) and CLAUDE.md's own conflict-check bug: a scan that read
    nothing is WARN, never PASS with '0 unresolved'."""
    from loregarden.services.thresholds.audit import audit_finding

    finding = audit_finding(_audit(unreadable=("CLAUDE.md", "skills.body:absorb-adapt")))

    assert finding.status is DoctorStatus.WARN
    assert "CLAUDE.md" in finding.finding
    assert "skills.body:absorb-adapt" in finding.finding
    assert "0 unresolved" not in finding.finding


def test_an_audit_that_examined_nothing_is_warn_not_pass():
    """A zero may be the detector. Weakness: a scan whose corpus resolved to
    nothing reports every count as zero, which reads as a spotless tree."""
    from loregarden.services.thresholds.audit import audit_finding

    finding = audit_finding(_audit(documents_quoting=0, documents_resolving=0, tier1_examined=0))
    assert finding.status is DoctorStatus.WARN


def test_tier1_detail_is_capped_at_ten_and_states_the_total():
    """AC12 clause (e): at most 10, stating the total when capped, as
    `path:line — document says N, <constant> is M`."""
    from loregarden.services.thresholds.audit import TIER1_DETAIL_CAP, audit_finding

    assert TIER1_DETAIL_CAP == 10
    failures = tuple(_failure(i) for i in range(1, 15))
    finding = audit_finding(_audit(tier1_unresolved=failures, documents_resolving=5))

    detail = [line for line in finding.finding.splitlines() if "AGENTS.md:" in line]
    assert len(detail) == TIER1_DETAIL_CAP, detail
    assert "14" in finding.finding
    assert "AGENTS.md:201 — document says 3001, " in finding.finding
    assert "3000" in detail[0]


def test_exactly_ten_failures_are_listed_without_a_truncation_notice():
    """Boundary: the cap is 'at most 10', so ten is the whole list and the
    'and N more' sentence must not appear."""
    from loregarden.services.thresholds.audit import audit_finding

    failures = tuple(_failure(i) for i in range(1, 11))
    finding = audit_finding(_audit(tier1_unresolved=failures, documents_resolving=9))

    detail = [line for line in finding.finding.splitlines() if "AGENTS.md:" in line]
    assert len(detail) == 10
    assert "more" not in finding.finding.lower()


def test_healthy_tree_is_one_line():
    """AC12 clause (e): at 19 quoting documents an exhaustive list is 19 lines
    of noise on a clean tree."""
    from loregarden.services.thresholds.audit import audit_finding

    finding = audit_finding(_audit())
    assert finding.status is DoctorStatus.PASS
    assert len(finding.finding.strip().splitlines()) == 1
    assert finding.remediation == ""


def test_the_per_class_and_hole_counts_are_published():
    """AC5: the audit also publishes the per-class Tier-2 counts, the two stated
    holes' counts, and the count of documents in each resolution mode. A hole
    with no number beside it is the exemption that reads as coverage."""
    from loregarden.services.thresholds.audit import audit_finding
    from loregarden.services.thresholds.documents import ResolutionMode
    from loregarden.services.thresholds.scan import Tier2Class

    finding = audit_finding(_audit())
    body = finding.finding.lower()
    for member in Tier2Class:
        assert member.value in body, member
    for member in ResolutionMode:
        assert member.value.lower() in body, member
    assert "single" in body
    assert "fence" in body


def test_a_raising_scan_is_never_a_pass(session, workspace, repo):
    """`run_checks` turns a raising check into a FAIL; this pins that the
    threshold check does not swallow its own scan error into a clean audit."""
    with mock.patch(
        "loregarden.services.doctor.run_audit", side_effect=OSError("corpus unreadable")
    ):
        finding = doctor.check_threshold_audit(session, workspace, repo)
    assert finding.status is not DoctorStatus.PASS
    assert "corpus unreadable" in finding.finding


def test_the_check_runs_the_real_audit_over_the_live_corpus(session, workspace, repo):
    """The integration end: the formatter tests above all accept a constructed
    audit, so without this nothing proves the check is wired to a real scan."""
    finding = doctor.check_threshold_audit(session, workspace, REPO_ROOT)
    assert finding.check is DoctorCheck.THRESHOLD_AUDIT
    assert finding.finding.strip()
    assert finding.status is not DoctorStatus.FAIL, finding.finding


def test_the_live_audit_counts_the_corpus_it_was_given():
    from loregarden.services.thresholds.audit import run_audit
    from loregarden.services.thresholds.documents import SOURCE_DOCS
    from loregarden.services.thresholds.registry import THRESHOLDS

    audit = run_audit(REPO_ROOT, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies={})
    assert audit.documents_quoting > 0
    assert audit.documents_quoting <= len(SOURCE_DOCS)
    assert audit.tier1_examined >= 20


def test_an_operator_owned_body_is_not_evaluated_rather_than_unreadable():
    """AC12 clauses (e) and (f), and the ticket's own third value.

    `documents.db_bodies` returns None for a body an operator owns and says in
    its own docstring that this "is a different fact from 'could not read it'".
    `scan.scan_corpus` appends it to `unreadable`, which is the WARN channel for
    a corpus the scan could not open, so a tree whose only condition is a
    deliberate non-check reports WARN with "could not be read" and a remediation
    telling the operator to make a readable file readable. That is 'not
    evaluated' being published as 'evaluated and broken', in the one ticket
    whose subject is that those are different facts.
    """
    from loregarden.services.thresholds.audit import audit_finding, run_audit
    from loregarden.services.thresholds.documents import SOURCE_DOCS
    from loregarden.services.thresholds.registry import THRESHOLDS

    audit = run_audit(
        REPO_ROOT,
        docs=SOURCE_DOCS,
        thresholds=THRESHOLDS,
        db_bodies={"skills.body:operator-owned": None},
    )

    assert audit.not_evaluated_documents == ("skills.body:operator-owned",)
    assert audit.unreadable == ()
    finding = audit_finding(audit)
    assert finding.status is DoctorStatus.PASS, finding.finding
    assert "could not be read" not in finding.finding


def test_the_audit_reads_this_checkout_not_the_workspace_under_test(session, workspace, tmp_path):
    """AC12 clause (f), and `check_threshold_audit`'s own docstring.

    That docstring states the corpus "is read from THIS checkout rather than
    from the workspace under test: the registry's locators are paths in this
    tree". The check passes the caller's `repo_root` straight through, so
    `loregarden_doctor workspace_slug=blobert` scans blobert's AGENTS.md against
    loregarden's registry and names loregarden's thirteen corpus documents as
    unreadable. Measured against the real blobert checkout: WARN, with a
    remediation telling the operator to declare blobert's missing files in
    loregarden's SOURCE_DOCS. One threshold-shaped sentence in that tree turns
    it into a FAIL about a registry that does not describe it.
    """
    foreign = tmp_path / "other-workspace"
    foreign.mkdir()
    (foreign / "AGENTS.md").write_text("The cap is 1200 lines at most.\n", encoding="utf-8")

    finding = doctor.check_threshold_audit(session, workspace, foreign)

    assert finding.status is not DoctorStatus.FAIL, finding.finding
    assert "could not be read" not in finding.finding, finding.finding


def test_threshold_audit_changes_no_react_surface():
    """AC12 clause (j): no file under `client/src/pages` or
    `client/src/components` is touched, and `grep -rli doctor client/src`
    matches test files and no page or component.

    The invariant is asserted, not the match count: ui-design measured two test
    files and the tree has one, and this test must not fail for a reason the
    ticket is not about. A later ticket that adds a pane reopens all five
    states; this is what keeps that an explicit decision rather than a drift.

    THE DETECTOR ASSERTS IT RAN before it trusts its silence (AC12 clause (j),
    finding lg-code-knowledge-2812). `grep` is shelled with `check=False`, so in
    a tree where `client/src` is absent or unreadable — a server-only checkout,
    a sparse clone, a future tree move — it exits non-zero with empty stdout,
    `offenders` is empty, and an empty list would read as "no React surface was
    touched" when nothing was looked at. That is the guard AC2 already applies
    to the corpus scan, applied to this grep.
    """
    import subprocess

    client_src = Path(REPO_ROOT) / "client" / "src"
    assert client_src.is_dir(), f"nothing to examine: {client_src} is not a directory"

    proc = subprocess.run(
        ["grep", "-rli", "doctor", "client/src"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # 0 matched, 1 matched nothing; 2 and above is grep itself failing, which is
    # the case an empty `offenders` would otherwise launder into a pass.
    assert proc.returncode in (0, 1), (proc.returncode, proc.stderr)
    hits = sorted(line for line in proc.stdout.splitlines() if line.strip())
    assert hits, "the grep matched nothing at all, so it examined nothing worth trusting"
    offenders = [
        hit
        for hit in hits
        if hit.startswith(("client/src/pages", "client/src/components")) and "__tests__" not in hit
    ]
    assert offenders == [], offenders


def test_an_unenforced_only_document_is_accounted_for_at_the_document_level():
    """AC5 clause (iii) / finding lg-code-knowledge-2813: an UNENFORCED quote is
    neither resolving nor unresolved — the invariant
    `test_unenforced_alone_is_a_pass_not_a_fail` states at the QUOTE level — and
    the DOCUMENT counts must hold the same distinction.

    Measured on this tree, `agent_context/agents/common_assets/test_selection_v1.md`
    holds Tier-1 quotes that are all UNENFORCED, so it sits inside
    `documents_quoting` and inside neither `documents_resolving` (no RESOLVED
    quote) nor `tier1_unresolved` (no failure). `documents_resolving` is
    `len(resolved_paths - failed_paths)`, so the pair publishes as
    "4 … quote a registered number and 3 resolve; 0 Tier-1 unresolved" — a drift
    ratio on a tree with no drift. Every quoting document must land in exactly
    one published bucket, and that bucket's count must reach the first line.
    """
    from loregarden.models.domain.threshold_enums import ResolutionOutcome
    from loregarden.services.thresholds.audit import audit_finding, run_audit
    from loregarden.services.thresholds.documents import SOURCE_DOCS
    from loregarden.services.thresholds.registry import THRESHOLDS
    from loregarden.services.thresholds.scan import QuoteTier, scan_corpus

    result = scan_corpus(REPO_ROOT, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies={})
    per_document: dict[str, set] = {}
    for quote in result.quotes:
        if quote.tier is QuoteTier.TIER_1:
            per_document.setdefault(quote.path, set()).add(quote.outcome)
    unenforced_only = {
        path
        for path, outcomes in per_document.items()
        if outcomes == {ResolutionOutcome.UNENFORCED}
    }
    assert unenforced_only, "no unenforced-only document in the corpus: this test examined nothing"

    audit = run_audit(REPO_ROOT, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies={})
    unresolved_documents = {failure.path for failure in audit.tier1_unresolved}
    published = getattr(audit, "documents_unenforced_only", None)
    assert published is not None, (
        "the document counts publish no bucket for a document whose every Tier-1 "
        f"quote is UNENFORCED; these fall in the gap: {sorted(unenforced_only)}"
    )
    assert published == len(unenforced_only), (published, sorted(unenforced_only))
    assert (
        audit.documents_resolving + len(unresolved_documents) + published == audit.documents_quoting
    ), (audit.documents_resolving, sorted(unresolved_documents), published, audit.documents_quoting)

    first = audit_finding(audit).finding.splitlines()[0]
    assert str(published) in first, first


def test_the_no_react_surface_detector_fails_when_there_is_nothing_to_examine(tmp_path):
    """AC12 clause (j) / finding lg-code-knowledge-2812: the detector must assert
    it RAN before it trusts its silence.

    `test_threshold_audit_changes_no_react_surface` shells `grep -rli doctor
    client/src` with `check=False` and asserts nothing about the return code or
    the hit count. Pointed at a tree with no `client/src` — a server-only
    checkout, a sparse clone, a future tree move — grep exits non-zero with
    empty stdout, `offenders` is empty, and the test passes having examined
    nothing while reporting "no React surface was touched". Pointed at such a
    tree it must FAIL. This is the guard AC2 already applies to the corpus scan.
    """
    import sys

    (tmp_path / "server").mkdir()
    with mock.patch.object(sys.modules[__name__], "REPO_ROOT", tmp_path):
        with pytest.raises(AssertionError):
            test_threshold_audit_changes_no_react_surface()

    test_threshold_audit_changes_no_react_surface()
