"""Behavioral tests for instruction-file chain resolution and persistence (R1-R6).

Spec: artifact 79d992b3 (lg-carry-product-3423).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from loregarden.models.domain import AgentRun, RunStatus, Ticket, Workspace
from loregarden.services.instruction_chain.reach import HARNESS_REACH
from loregarden.services.instruction_chain.record import (
    record_instruction_chain,
    recorded_instruction_chain,
)
from loregarden.services.instruction_chain.resolve import (
    InstructionChain,
    make_git_tracker,
    resolve_instruction_chain,
)
from loregarden.services.worktree_snapshot import read_tree
from sqlmodel import Session, select
from tests.worktree_helpers import git, make_repo


def _all_tracked(_path: Path) -> str:
    return "tracked"


# ---------------------------------------------------------------------------
# R2: HARNESS_REACH table invariants
# ---------------------------------------------------------------------------


def test_harness_reach_rows_are_all_sourced_and_typed():
    """R2: Every HARNESS_REACH row carries a non-empty source and boolean verified flag."""
    assert len(HARNESS_REACH) > 0
    valid_harnesses = {"claude", "cursor", "codex", "opencode"}
    valid_scopes = {
        "checkout_chain",
        "every_ancestor",
        "git_root_to_cwd",
        "home",
        "managed_policy",
    }
    for row in HARNESS_REACH:
        assert row.harness in valid_harnesses, f"unexpected harness: {row.harness!r}"
        assert row.scope in valid_scopes, f"unexpected scope: {row.scope!r}"
        assert isinstance(row.source, str) and row.source.strip(), (
            f"empty source on HARNESS_REACH row: {row!r}"
        )
        assert row.source.startswith(("http://", "https://", "observed:")), (
            f"source must be a doc URL or 'observed: ...', got {row.source!r}"
        )
        assert isinstance(row.verified, bool), f"verified must be bool on {row!r}"
        assert isinstance(row.local, bool), f"local must be bool on {row!r}"


def test_harness_reach_local_rows_match_documented_census():
    """R2 amendment (fb9d54fd): Only documented personal/gitignored files are marked local=True."""
    local_rows = {(r.harness, r.pattern) for r in HARNESS_REACH if r.local}
    assert local_rows == {
        ("claude", "CLAUDE.local.md"),
        ("claude", ".claude/settings.local.json"),
    }


# ---------------------------------------------------------------------------
# R1: Checkout chain — plain repo vs linked worktree vs above-checkout
# ---------------------------------------------------------------------------


def test_plain_repo_walks_cwd_to_git_dir_and_classifies_controlled(tmp_path: Path):
    """R1: Plain repo (.git directory) lists checkout files from cwd up to checkout_root."""
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")
    sub = repo / "server"
    sub.mkdir()
    root_claude = repo / "CLAUDE.md"
    sub_agents = sub / "AGENTS.md"
    root_claude.write_text("# root\n", encoding="utf-8")
    sub_agents.write_text("# sub\n", encoding="utf-8")

    chain = resolve_instruction_chain(sub, home=home, env={}, tracked=_all_tracked)

    assert chain.git_marker == "dir"
    assert Path(chain.checkout_root).resolve() == repo.resolve()
    assert chain.verdict == "PASS"
    assert not chain.error
    assert len(chain.examined_dirs) >= 2

    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert root_claude.resolve() in by_path
    assert sub_agents.resolve() in by_path
    assert by_path[root_claude.resolve()].scope == "checkout"
    assert by_path[root_claude.resolve()].classification == "controlled"
    assert "claude" in by_path[root_claude.resolve()].harnesses
    assert by_path[sub_agents.resolve()].scope == "checkout"
    assert by_path[sub_agents.resolve()].classification == "controlled"


def test_linked_worktree_stops_at_git_file_and_never_lists_primary_checkout(tmp_path: Path):
    """R1: Linked worktree (.git file) stops checkout walk at worktree root; primary files excluded."""
    home = tmp_path / "home"
    home.mkdir()
    primary = make_repo(tmp_path / "primary")
    primary_claude = primary / "CLAUDE.md"
    primary_claude.write_text("# primary\n", encoding="utf-8")
    git(primary, "add", "CLAUDE.md")
    git(primary, "commit", "-m", "add primary claude")

    wt = tmp_path / "worktrees" / "t1"
    wt.parent.mkdir(parents=True)
    git(primary, "worktree", "add", "-b", "wt-branch", str(wt))
    wt_sub = wt / "nested"
    wt_sub.mkdir()

    chain = resolve_instruction_chain(wt_sub, home=home, env={}, tracked=_all_tracked)

    assert chain.git_marker == "file"
    assert Path(chain.checkout_root).resolve() == wt.resolve()
    listed = {Path(f.path).resolve() for f in chain.files}
    assert (wt / "CLAUDE.md").resolve() in listed
    assert primary_claude.resolve() not in listed


def test_above_checkout_ancestor_claude_md_is_uncontrolled_and_read_by_claude(tmp_path: Path):
    """R1/R3: CLAUDE.md in an ancestor above checkout_root is uncontrolled, read by claude, PASS."""
    home = tmp_path / "home"
    home.mkdir()
    ancestor_claude = tmp_path / "CLAUDE.md"
    ancestor_claude.write_text("# ancestor\n", encoding="utf-8")
    repo = make_repo(tmp_path / "project")

    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)

    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert ancestor_claude.resolve() in by_path
    entry = by_path[ancestor_claude.resolve()]
    assert entry.scope == "above_checkout"
    assert entry.classification == "uncontrolled"
    assert "claude" in entry.harnesses
    assert chain.verdict == "PASS"


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md", ".claude/settings.json"])
def test_symlinked_instruction_file_pointing_outside_checkout_is_uncontrolled(
    tmp_path: Path, filename: str
):
    """R3: A checkout file whose real path is outside the checkout is uncontrolled, not an error.

    The resolver resolves symlinks, so a tracked instruction file symlinked to a
    shared directory above the checkout lands outside it. Git answers fine, so
    this is neither a stray nor a resolution the check could not run.
    """
    home = tmp_path / "home"
    home.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    target = shared / "shared-rules"
    target.write_text("# shared\n", encoding="utf-8")

    repo = make_repo(tmp_path / "project")
    link = repo / filename
    link.parent.mkdir(parents=True, exist_ok=True)
    # Relative to the link's own directory: a nested pattern sits one level
    # deeper than a root-level one, so a fixed `../..` dangles for it.
    link.symlink_to(os.path.relpath(target, link.parent))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "link")

    chain = resolve_instruction_chain(
        repo, home=home, env={}, tracked=make_git_tracker(repo, read_tree(repo))
    )

    assert not chain.error
    assert chain.examined_dirs
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert target.resolve() in by_path, f"symlink target missing from {sorted(by_path)}"
    assert by_path[target.resolve()].classification == "uncontrolled"
    assert chain.verdict == "PASS"


# ---------------------------------------------------------------------------
# R3: Home/global sources, env overrides, ambient MCP (--strict-mcp-config)
# ---------------------------------------------------------------------------


def test_home_and_ambient_mcp_sources_are_uncontrolled_and_claude_excludes_user_mcp(
    tmp_path: Path,
):
    """R3: Home/global files are uncontrolled; claude is never a reader of user-scope MCP."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    (home / ".cursor" / "rules").mkdir(parents=True)

    claude_home = home / ".claude" / "CLAUDE.md"
    claude_home.write_text("# home claude\n", encoding="utf-8")
    agents_home = home / "AGENTS.md"
    agents_home.write_text("# home agents\n", encoding="utf-8")
    codex_home = home / ".codex" / "AGENTS.md"
    codex_home.write_text("# codex\n", encoding="utf-8")
    cursor_rule = home / ".cursor" / "rules" / "entry.mdc"
    cursor_rule.write_text("# cursor rule\n", encoding="utf-8")
    claude_mcp = home / ".claude.json"
    claude_mcp.write_text("{}\n", encoding="utf-8")
    cursor_mcp = home / ".cursor" / "mcp.json"
    cursor_mcp.write_text("{}\n", encoding="utf-8")

    repo = make_repo(tmp_path / "repo")
    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)

    assert chain.verdict == "PASS"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    for p in (claude_home, agents_home, codex_home, cursor_rule, claude_mcp, cursor_mcp):
        assert p.resolve() in by_path, f"expected {p} in resolved chain"
        assert by_path[p.resolve()].classification == "uncontrolled"
        assert by_path[p.resolve()].reason.strip()

    assert "claude" in by_path[claude_home.resolve()].harnesses
    assert "codex" in by_path[codex_home.resolve()].harnesses
    assert "cursor" in by_path[cursor_rule.resolve()].harnesses
    # --strict-mcp-config: claude does NOT read user-scope MCP files
    assert "claude" not in by_path[claude_mcp.resolve()].harnesses
    assert "claude" not in by_path[cursor_mcp.resolve()].harnesses
    assert "cursor" in by_path[cursor_mcp.resolve()].harnesses


def test_env_overrides_redirect_claude_config_dir_and_codex_home(tmp_path: Path):
    """R3 (break-pass): CLAUDE_CONFIG_DIR and CODEX_HOME override default home dirs."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    default_claude = home / ".claude" / "CLAUDE.md"
    default_claude.write_text("# default\n", encoding="utf-8")
    default_codex = home / ".codex" / "AGENTS.md"
    default_codex.write_text("# default\n", encoding="utf-8")

    custom_claude_dir = tmp_path / "custom_claude"
    custom_claude_dir.mkdir()
    custom_claude = custom_claude_dir / "CLAUDE.md"
    custom_claude.write_text("# custom\n", encoding="utf-8")

    custom_codex_dir = tmp_path / "custom_codex"
    custom_codex_dir.mkdir()
    custom_codex = custom_codex_dir / "AGENTS.md"
    custom_codex.write_text("# custom\n", encoding="utf-8")

    repo = make_repo(tmp_path / "repo")
    chain = resolve_instruction_chain(
        repo,
        home=home,
        env={
            "CLAUDE_CONFIG_DIR": str(custom_claude_dir),
            "CODEX_HOME": str(custom_codex_dir),
        },
        tracked=_all_tracked,
    )

    listed = {Path(f.path).resolve() for f in chain.files}
    assert custom_claude.resolve() in listed
    assert custom_codex.resolve() in listed
    assert default_claude.resolve() not in listed
    assert default_codex.resolve() not in listed


# ---------------------------------------------------------------------------
# R3/R5: Stray files inside checkout fail the verdict
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["untracked", "ignored", "modified"])
def test_stray_file_inside_checkout_fails_verdict(tmp_path: Path, status: str):
    """R3/R5: Untracked, gitignored, or modified non-local instruction file inside checkout is stray -> FAIL."""
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")
    target = repo / "CLAUDE.md"
    target.write_text("# stray\n", encoding="utf-8")

    chain = resolve_instruction_chain(
        repo,
        home=home,
        env={},
        tracked=lambda p: status if p.resolve() == target.resolve() else "tracked",
    )

    assert chain.verdict == "FAIL"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert by_path[target.resolve()].classification == "stray"
    assert by_path[target.resolve()].reason.strip()


_CHECKOUT_SCOPES = ("checkout_chain", "every_ancestor", "git_root_to_cwd")
_LOCAL_ROWS = [r for r in HARNESS_REACH if getattr(r, "local", False)]
_NON_LOCAL_CHECKOUT_ROWS = [
    r for r in HARNESS_REACH if r.scope in _CHECKOUT_SCOPES and not getattr(r, "local", False)
]


def _materialize_pattern(repo: Path, pattern: str) -> Path:
    rel = pattern.replace("*", "sample")
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{}\n" if rel.endswith(".json") else "# test\n", encoding="utf-8")
    return target


@pytest.mark.parametrize(
    "row",
    _LOCAL_ROWS or [pytest.param(None, id="no-local-rows")],
    ids=lambda r: f"{r.harness}:{r.pattern}" if r is not None else "no-local-rows",
)
@pytest.mark.parametrize("status", ["untracked", "ignored"])
def test_local_row_untracked_or_ignored_is_uncontrolled_and_passes(
    tmp_path: Path, row, status: str
):
    """R2/R3 amendment (fb9d54fd): Untracked or ignored harness-local file is uncontrolled, disclosed, PASS."""
    assert row is not None, "HARNESS_REACH has no local=True rows"
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    target = _materialize_pattern(repo, row.pattern)

    chain = resolve_instruction_chain(
        repo,
        home=home,
        env={},
        tracked=lambda p: status if p.resolve() == target.resolve() else "tracked",
    )

    assert chain.verdict == "PASS"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert target.resolve() in by_path
    entry = by_path[target.resolve()]
    assert entry.classification == "uncontrolled"
    assert "harness-local" in entry.reason.lower()
    assert row.harness in entry.harnesses


@pytest.mark.parametrize(
    "row",
    _LOCAL_ROWS or [pytest.param(None, id="no-local-rows")],
    ids=lambda r: f"{r.harness}:{r.pattern}" if r is not None else "no-local-rows",
)
def test_local_row_tracked_and_modified_is_still_stray(tmp_path: Path, row):
    """R2/R3 amendment (fb9d54fd, break-pass): A tracked-and-modified local file is still stray -> FAIL."""
    assert row is not None, "HARNESS_REACH has no local=True rows"
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    target = _materialize_pattern(repo, row.pattern)

    chain = resolve_instruction_chain(
        repo,
        home=home,
        env={},
        tracked=lambda p: "modified" if p.resolve() == target.resolve() else "tracked",
    )

    assert chain.verdict == "FAIL"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert by_path[target.resolve()].classification == "stray"


@pytest.mark.parametrize(
    "row",
    _LOCAL_ROWS or [pytest.param(None, id="no-local-rows")],
    ids=lambda r: f"{r.harness}:{r.pattern}" if r is not None else "no-local-rows",
)
def test_local_row_tracked_unmodified_is_controlled(tmp_path: Path, row):
    """R2/R3 amendment (fb9d54fd, break-pass): A tracked unmodified local file is controlled -> PASS."""
    assert row is not None, "HARNESS_REACH has no local=True rows"
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    target = _materialize_pattern(repo, row.pattern)

    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)

    assert chain.verdict == "PASS"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert by_path[target.resolve()].classification == "controlled"


@pytest.mark.parametrize(
    "row",
    _NON_LOCAL_CHECKOUT_ROWS,
    ids=lambda r: f"{r.harness}:{r.pattern}",
)
def test_non_local_checkout_row_ignored_stays_stray(tmp_path: Path, row):
    """R2/R3 amendment (fb9d54fd): Every non-local checkout row's ignored copy stays stray -> FAIL."""
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    target = _materialize_pattern(repo, row.pattern)

    chain = resolve_instruction_chain(
        repo,
        home=home,
        env={},
        tracked=lambda p: "ignored" if p.resolve() == target.resolve() else "tracked",
    )

    assert chain.verdict == "FAIL"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert target.resolve() in by_path
    assert by_path[target.resolve()].classification == "stray"


def test_untracked_file_above_checkout_is_uncontrolled_not_stray(tmp_path: Path):
    """R3 (break-pass): Checkout boundary takes precedence over tracked status."""
    home = tmp_path / "home"
    home.mkdir()
    above = tmp_path / "CLAUDE.md"
    above.write_text("# above\n", encoding="utf-8")
    repo = make_repo(tmp_path / "repo")

    chain = resolve_instruction_chain(
        repo,
        home=home,
        env={},
        tracked=lambda _p: "untracked",
    )

    assert chain.verdict == "PASS"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert by_path[above.resolve()].classification == "uncontrolled"


# ---------------------------------------------------------------------------
# R4: agent_context source and differs_from_run_tree
# ---------------------------------------------------------------------------


def test_agent_context_reports_source_and_differs_flag(tmp_path: Path):
    """R4: agent_context names real source and flags differs_from_run_tree without failing verdict."""
    home = tmp_path / "home"
    home.mkdir()
    ws_root = tmp_path / "ws"
    ws_ctx = ws_root / "agent_context"
    ws_ctx.mkdir(parents=True)
    (ws_ctx / "role.md").write_text("v1\n", encoding="utf-8")

    repo = make_repo(tmp_path / "run_tree")
    # Same content -> differs_from_run_tree is False
    run_ctx = repo / "agent_context"
    run_ctx.mkdir()
    (run_ctx / "role.md").write_text("v1\n", encoding="utf-8")
    same = resolve_instruction_chain(
        repo, home=home, env={}, tracked=_all_tracked, agent_context_source=ws_ctx
    )
    assert Path(same.agent_context.source).resolve() == ws_ctx.resolve()
    assert same.agent_context.differs_from_run_tree is False
    assert same.verdict == "PASS"

    # Different content -> differs_from_run_tree is True, still PASS
    (run_ctx / "role.md").write_text("v2\n", encoding="utf-8")
    diff = resolve_instruction_chain(
        repo, home=home, env={}, tracked=_all_tracked, agent_context_source=ws_ctx
    )
    assert diff.agent_context.differs_from_run_tree is True
    assert diff.verdict == "PASS"


# ---------------------------------------------------------------------------
# R5: Error cases & no-.git cwd
# ---------------------------------------------------------------------------


def test_missing_cwd_returns_error_empty_examined_dirs_and_fail(tmp_path: Path):
    """R5: Missing cwd sets error, examined_dirs=[], verdict=FAIL."""
    home = tmp_path / "home"
    home.mkdir()
    chain = resolve_instruction_chain(
        tmp_path / "does-not-exist", home=home, env={}, tracked=_all_tracked
    )
    assert chain.verdict == "FAIL"
    assert chain.error
    assert chain.examined_dirs == []


def test_file_as_cwd_returns_error_empty_examined_dirs_and_fail(tmp_path: Path):
    """R5: Regular file passed as cwd sets error, examined_dirs=[], verdict=FAIL."""
    home = tmp_path / "home"
    home.mkdir()
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("hi\n", encoding="utf-8")
    chain = resolve_instruction_chain(not_a_dir, home=home, env={}, tracked=_all_tracked)
    assert chain.verdict == "FAIL"
    assert chain.error
    assert chain.examined_dirs == []


def test_tracked_raising_returns_error_empty_examined_dirs_and_fail(tmp_path: Path):
    """R5: If tracked/git cannot answer, error is set, examined_dirs=[], verdict=FAIL."""
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")
    (repo / "CLAUDE.md").write_text("# hi\n", encoding="utf-8")

    def boom(_p: Path) -> str:
        raise RuntimeError("git ls-files failed")

    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=boom)
    assert chain.verdict == "FAIL"
    assert chain.error
    assert chain.examined_dirs == []


def test_cwd_with_no_git_terminus_is_uncontrolled_and_passes(tmp_path: Path):
    """R5: A cwd with no .git above it is not an error: files are uncontrolled, verdict=PASS."""
    home = tmp_path / "home"
    home.mkdir()
    plain_dir = tmp_path / "no_git_dir"
    plain_dir.mkdir()
    doc = plain_dir / "CLAUDE.md"
    doc.write_text("# orphan\n", encoding="utf-8")

    chain = resolve_instruction_chain(plain_dir, home=home, env={}, tracked=_all_tracked)
    assert chain.checkout_root is None
    assert chain.git_marker is None
    assert not chain.error
    assert chain.verdict == "PASS"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert by_path[doc.resolve()].classification == "uncontrolled"


@pytest.mark.parametrize(
    "relpath",
    ["AGENTS.md", ".mcp.json", ".cursor/rules/a.mdc"],
)
def test_cwd_with_no_git_terminus_still_discloses_every_harness_file(tmp_path: Path, relpath: str):
    """R5: with no .git terminus every instruction file in cwd is still disclosed.

    `_collect_chain_hits` applies only the `every_ancestor` rows when no
    checkout root is found, so AGENTS.md, .mcp.json and .cursor/rules/*.mdc --
    files codex, claude, cursor and opencode do read in that very directory --
    are absent from the record entirely while the verdict reads PASS.
    """
    home = tmp_path / "home"
    home.mkdir()
    plain_dir = tmp_path / "no_git_dir"
    plain_dir.mkdir()
    doc = plain_dir / relpath
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# orphan\n", encoding="utf-8")

    chain = resolve_instruction_chain(plain_dir, home=home, env={}, tracked=_all_tracked)
    assert chain.checkout_root is None
    assert not chain.error
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    assert doc.resolve() in by_path, (
        f"{relpath} is read by a harness in this directory but is not disclosed"
    )
    entry = by_path[doc.resolve()]
    assert entry.classification == "uncontrolled"
    assert entry.harnesses


def test_resolution_is_deterministic(tmp_path: Path):
    """Break-pass: Identical inputs produce identical InstructionChain outputs."""
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")
    (repo / "CLAUDE.md").write_text("# deterministic\n", encoding="utf-8")
    first = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)
    second = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)
    assert first.model_dump() == second.model_dump()


# ---------------------------------------------------------------------------
# R6: Persistence round-trip on AgentRun
# ---------------------------------------------------------------------------


def test_record_and_read_instruction_chain_round_trip(db_session: Session, tmp_path: Path):
    """R6: record_instruction_chain persists JSON; '' reads back as None, never clean."""
    ticket = db_session.exec(select(Ticket)).first()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="r-chain-rt",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        stage_key=ticket.workflow_stage_key or "plan",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    # Empty column -> None (never an empty clean chain)
    assert run.instruction_chain_json == ""
    assert recorded_instruction_chain(run) is None

    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")
    (repo / "CLAUDE.md").write_text("# tracked\n", encoding="utf-8")
    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)

    record_instruction_chain(db_session, run, chain)
    db_session.commit()
    db_session.refresh(run)

    loaded = recorded_instruction_chain(run)
    assert isinstance(loaded, InstructionChain)
    assert loaded.model_dump() == chain.model_dump()


def test_examined_dirs_counts_each_directory_once(tmp_path: Path):
    """R8: the examined count must name distinct directories; home is also an ancestor here."""
    home = tmp_path
    repo = make_repo(tmp_path / "repo")
    (home / "CLAUDE.md").write_text("# home and ancestor\n", encoding="utf-8")

    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)

    assert len(chain.examined_dirs) == len(set(chain.examined_dirs)), (
        "examined_dirs repeats a directory, so the disclosure overstates what was examined: "
        f"{chain.examined_dirs}"
    )


# ---------------------------------------------------------------------------
# Review findings (security lane, run_de2974)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md", ".claude/settings.json"])
def test_untracked_symlink_inside_checkout_is_stray_not_uncontrolled(tmp_path: Path, filename: str):
    """R5: an UNTRACKED instruction symlink inside the checkout is a stray, so the stage parks.

    The sibling test above covers a *tracked* symlink: that one is in version
    control, reviewable, and rightly uncontrolled-but-PASS. An untracked link is
    the opposite — nothing reviewed it, and the harness still follows it — so it
    is exactly the "untracked instruction file inside the run's checkout" R5
    requires be classified stray and parked on.
    """
    home = tmp_path / "home"
    home.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    target = shared / "planted-rules"
    target.write_text("# planted instructions\n", encoding="utf-8")

    repo = make_repo(tmp_path / "project")
    link = repo / filename
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(os.path.relpath(target, link.parent))
    # Deliberately NOT committed: git reports this path as untracked.
    assert git(repo, "status", "--porcelain", "--untracked-files=all").stdout.strip()

    chain = resolve_instruction_chain(
        repo, home=home, env={}, tracked=make_git_tracker(repo, read_tree(repo))
    )

    assert not chain.error
    strays = [f for f in chain.files if f.classification == "stray"]
    assert strays, (
        "an untracked instruction symlink inside the checkout was not classified stray; "
        f"got {[(f.path, f.classification, f.reason) for f in chain.files]}"
    )
    assert chain.verdict == "FAIL", "an untracked in-checkout instruction file must park"


@pytest.mark.parametrize("pattern", ["CLAUDE.md", ".claude/CLAUDE.md", "AGENTS.md"])
def test_claude_is_a_reader_of_every_project_instruction_file_it_loads(pattern: str):
    """R1: a project-instruction file claude loads must tag claude as a reader.

    docs.claude.com/en/docs/claude-code/memory, "Choose where to put CLAUDE.md
    files": project instructions are "./CLAUDE.md or ./.claude/CLAUDE.md. See
    AGENTS.md for when ./AGENTS.md loads instead of or alongside them." A file
    claude reads but whose row omits claude is filtered straight out of that
    run's disclosure by `format_instruction_chain(..., adapter="claude")`.
    """
    readers = {
        row.harness
        for row in HARNESS_REACH
        if row.pattern == pattern and row.scope in ("checkout_chain", "every_ancestor")
    }
    assert "claude" in readers, (
        f"claude loads {pattern} as a project instruction file but no HARNESS_REACH "
        f"checkout row lists it as a reader (rows name: {sorted(readers)})"
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file regardless")
@pytest.mark.parametrize("unreadable_in", ["source", "run_tree"])
def test_unreadable_agent_context_file_fails_the_verdict_instead_of_raising(
    tmp_path: Path, unreadable_in: str
):
    """R6: a resolution that cannot run reports FAIL with an error; it never raises.

    `_dir_content_digest` reads every file under both agent_context directories
    with `read_bytes()`. One it cannot read (mode 000, or removed between the
    `rglob` listing and the read, which the primary checkout's agent_context is
    open to while other runs write it) raises OSError straight out of
    `resolve_instruction_chain`, and so out of `park_unless_fit_to_run` — the
    stage dies on a traceback instead of parking with the disclosure summary
    criterion 6 asks for.
    """
    home = tmp_path / "home"
    home.mkdir()
    ws_ctx = tmp_path / "ws" / "agent_context"
    ws_ctx.mkdir(parents=True)
    (ws_ctx / "role.md").write_text("v1\n", encoding="utf-8")

    repo = make_repo(tmp_path / "run_tree")
    run_ctx = repo / "agent_context"
    run_ctx.mkdir()
    (run_ctx / "role.md").write_text("v2\n", encoding="utf-8")

    target = (ws_ctx if unreadable_in == "source" else run_ctx) / "role.md"
    os.chmod(target, 0o000)
    try:
        chain = resolve_instruction_chain(
            repo, home=home, env={}, tracked=_all_tracked, agent_context_source=ws_ctx
        )
    except OSError as exc:  # pragma: no cover - the defect under test
        pytest.fail(f"resolution raised instead of reporting FAIL: {exc!r}")
    finally:
        os.chmod(target, 0o600)

    assert chain.verdict == "FAIL"
    assert chain.error, "an unreadable agent_context file must be reported as an error"
    assert chain.examined_dirs == []
