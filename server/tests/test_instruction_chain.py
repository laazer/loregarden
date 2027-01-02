"""Behavioral tests for instruction-file chain resolution and persistence (R1-R6).

Spec: artifact 79d992b3 (lg-carry-product-3423); census a752ae70 (lg-carry-product-3503).
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.models.domain import AgentRun, RunStatus, Ticket, Workspace
from loregarden.services.instruction_chain.reach import HARNESS_REACH
from loregarden.services.instruction_chain.record import (
    record_instruction_chain,
    recorded_instruction_chain,
)
from loregarden.services.instruction_chain.resolve import (
    InstructionChain,
    InstructionFileEntry,
    make_git_tracker,
    resolve_instruction_chain,
)
from loregarden.services.worktree_snapshot import read_tree
from sqlmodel import Session, select
from tests.worktree_helpers import git, make_repo


def _all_tracked(_path: Path) -> str:
    return "tracked"


def _by_resolved(chain: InstructionChain) -> dict[Path, InstructionFileEntry]:
    return {Path(entry.path).resolve(): entry for entry in chain.files}


def _assert_uncontrolled(
    by_path: dict[Path, InstructionFileEntry],
    path: Path,
    *,
    scope: str,
    harness: str | None = None,
    reason: str | None = None,
) -> None:
    resolved = path.resolve()
    assert resolved in by_path, f"expected {path} on the chain"
    entry = by_path[resolved]
    assert entry.classification == "uncontrolled", entry.reason
    assert entry.scope == scope
    assert entry.reason.strip()
    if reason is not None:
        assert entry.reason == reason
    if harness is not None:
        assert harness in entry.harnesses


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


_HOME_OUTSIDE = "home file outside checkout"
_ABOVE_OUTSIDE = "above_checkout file outside checkout"
_STRICT_MCP = "present, not read by claude (--strict-mcp-config)"
_HOME_REACH_PATTERNS = frozenset(
    {
        ".claude/CLAUDE.md",
        ".claude/settings.json",
        "AGENTS.md",
        ".codex/AGENTS.md",
        ".codex/AGENTS.override.md",
        ".cursor/rules/*.mdc",
        ".cursor/mcp.json",
    }
)


def test_r3_census_default_outside_sources_are_uncontrolled_and_pass(tmp_path: Path):
    """R3 C1–C3/C5/C7/C8/C10/C12–C14: every default outside-checkout source is uncontrolled.

    Live PASS records store `scope=home`, `classification=uncontrolled`,
    `reason='home file outside checkout'` for ~/.claude/settings.json and the
    other default home files, and `reason='present, not read by claude
    (--strict-mcp-config)'` with empty harnesses for ~/.claude.json. Near miss
    from those same records: checkout `.claude/CLAUDE.md` is `scope=checkout` /
    `controlled` / `tracked and unmodified inside checkout`. Live records
    currently hold no above_checkout, managed_policy, or AGENTS.override.md row.
    """
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    (home / ".cursor" / "rules").mkdir(parents=True)

    ancestor_claude = tmp_path / "CLAUDE.md"
    ancestor_claude.write_text("# ancestor\n", encoding="utf-8")
    ancestor_local = tmp_path / "CLAUDE.local.md"
    ancestor_local.write_text("# ancestor local\n", encoding="utf-8")
    planted = {
        home / ".claude" / "CLAUDE.md": ("home", "claude", _HOME_OUTSIDE),
        home / ".claude" / "settings.json": ("home", "claude", _HOME_OUTSIDE),
        home / "AGENTS.md": ("home", "cursor", _HOME_OUTSIDE),
        home / ".codex" / "AGENTS.md": ("home", "codex", _HOME_OUTSIDE),
        home / ".codex" / "AGENTS.override.md": ("home", "codex", _HOME_OUTSIDE),
        home / ".cursor" / "rules" / "entry.mdc": ("home", "cursor", _HOME_OUTSIDE),
        home / ".cursor" / "mcp.json": ("home", "cursor", _HOME_OUTSIDE),
        home / ".claude.json": ("home", None, _STRICT_MCP),
        ancestor_claude: ("above_checkout", "claude", _ABOVE_OUTSIDE),
        ancestor_local: ("above_checkout", "claude", _ABOVE_OUTSIDE),
    }
    for path in planted:
        path.write_text("{}\n" if path.suffix == ".json" else "# planted\n", encoding="utf-8")

    repo = make_repo(tmp_path / "project")
    checkout_claude = repo / ".claude" / "CLAUDE.md"
    checkout_claude.parent.mkdir()
    checkout_claude.write_text("# checkout\n", encoding="utf-8")
    git(repo, "add", ".claude/CLAUDE.md")
    git(repo, "commit", "-m", "checkout claude")

    chain = resolve_instruction_chain(repo, home=home, env={}, tracked=_all_tracked)

    assert chain.verdict == "PASS"
    assert not chain.error
    by_path = _by_resolved(chain)
    for path, (scope, harness, reason) in planted.items():
        _assert_uncontrolled(by_path, path, scope=scope, harness=harness, reason=reason)
    claude_mcp = by_path[(home / ".claude.json").resolve()]
    assert claude_mcp.harnesses == []
    assert "claude" not in by_path[(home / ".cursor" / "mcp.json").resolve()].harnesses
    checkout_entry = by_path[checkout_claude.resolve()]
    assert checkout_entry.scope == "checkout"
    assert checkout_entry.classification == "controlled"
    assert checkout_entry.reason == "tracked and unmodified inside checkout"
    reach_home = {row.pattern for row in HARNESS_REACH if row.scope == "home"}
    assert reach_home == _HOME_REACH_PATTERNS
    reach_ancestors = {row.pattern for row in HARNESS_REACH if row.scope == "every_ancestor"}
    assert reach_ancestors == {"CLAUDE.md", "CLAUDE.local.md"}


_DARWIN_POLICY = Path("/Library/Application Support/ClaudeCode/CLAUDE.md")
_LINUX_POLICY = Path("/etc/claude-code/CLAUDE.md")


def _force_policy_is_file(forced: Path):
    real_is_file = Path.is_file
    forced_resolved = forced.resolve()

    def _is_file(self: Path) -> bool:
        if self == forced or self.resolve() == forced_resolved:
            return True
        return real_is_file(self)

    return _is_file


@pytest.mark.parametrize(
    ("platform", "forced", "other"),
    [
        ("darwin", _DARWIN_POLICY, _LINUX_POLICY),
        ("linux", _LINUX_POLICY, _DARWIN_POLICY),
    ],
)
def test_managed_policy_forced_present_is_uncontrolled_and_passes(
    tmp_path: Path, platform: str, forced: Path, other: Path
):
    """R3 C15/C16: a forced managed-policy path is uncontrolled; the other OS path is absent.

    This host has neither policy file. The test forces `is_file` rather than
    reading the live host. On darwin the linux path is stored resolved
    (`/private/etc/claude-code/CLAUDE.md`).
    """
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")

    with patch.object(Path, "is_file", _force_policy_is_file(forced)):
        chain = resolve_instruction_chain(
            repo, home=home, env={}, tracked=_all_tracked, platform=platform
        )

    assert chain.verdict == "PASS"
    assert not chain.error
    by_path = _by_resolved(chain)
    _assert_uncontrolled(
        by_path,
        forced,
        scope="managed_policy",
        harness="claude",
        reason="managed_policy file outside checkout",
    )
    assert other.resolve() not in by_path
    # Spec a752ae70: the record stores the resolved path, which on this darwin
    # host is /private/etc/claude-code/CLAUDE.md for the linux policy file.
    # `_by_resolved` would still match an unresolved stored path.
    stored = next(f for f in chain.files if Path(f.path).resolve() == forced.resolve())
    assert stored.path == str(forced.resolve())
    # The is_file mock must not make every missing path look present.
    assert (repo / "CLAUDE.md").resolve() not in by_path


def _hide_policy_is_file():
    real_is_file = Path.is_file
    hidden = {_DARWIN_POLICY.resolve(), _LINUX_POLICY.resolve()}

    def _is_file(self: Path) -> bool:
        if self.resolve() in hidden:
            return False
        return real_is_file(self)

    return _is_file


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_managed_policy_absent_is_not_listed(tmp_path: Path, platform: str):
    """R3 C15/C16 break-pass: a policy path that is not a file is not listed.

    The forced-present test still passes if the resolver lists the platform
    path without consulting is_file. Hide both policy paths so this does not
    depend on the live host.
    """
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / "repo")

    with patch.object(Path, "is_file", _hide_policy_is_file()):
        chain = resolve_instruction_chain(
            repo, home=home, env={}, tracked=_all_tracked, platform=platform
        )

    assert chain.verdict == "PASS"
    assert not chain.error
    by_path = _by_resolved(chain)
    assert _DARWIN_POLICY.resolve() not in by_path
    assert _LINUX_POLICY.resolve() not in by_path


def test_env_overrides_redirect_claude_config_dir_and_codex_home(tmp_path: Path):
    """R3 C4/C6/C9/C11: env overrides list custom paths as uncontrolled and omit defaults.

    Listing alone would still pass if a custom file were classified stray or
    controlled; AC1 requires uncontrolled and verdict PASS.
    """
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    default_claude = home / ".claude" / "CLAUDE.md"
    default_claude.write_text("# default\n", encoding="utf-8")
    default_settings = home / ".claude" / "settings.json"
    default_settings.write_text("{}\n", encoding="utf-8")
    default_codex = home / ".codex" / "AGENTS.md"
    default_codex.write_text("# default\n", encoding="utf-8")
    default_override = home / ".codex" / "AGENTS.override.md"
    default_override.write_text("# default override\n", encoding="utf-8")

    custom_claude_dir = tmp_path / "custom_claude"
    custom_claude_dir.mkdir()
    custom_claude = custom_claude_dir / "CLAUDE.md"
    custom_claude.write_text("# custom\n", encoding="utf-8")
    custom_settings = custom_claude_dir / "settings.json"
    custom_settings.write_text("{}\n", encoding="utf-8")

    custom_codex_dir = tmp_path / "custom_codex"
    custom_codex_dir.mkdir()
    custom_codex = custom_codex_dir / "AGENTS.md"
    custom_codex.write_text("# custom\n", encoding="utf-8")
    custom_override = custom_codex_dir / "AGENTS.override.md"
    custom_override.write_text("# custom override\n", encoding="utf-8")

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

    assert chain.verdict == "PASS"
    assert not chain.error
    by_path = _by_resolved(chain)
    _assert_uncontrolled(
        by_path, custom_claude, scope="home", harness="claude", reason=_HOME_OUTSIDE
    )
    _assert_uncontrolled(
        by_path, custom_settings, scope="home", harness="claude", reason=_HOME_OUTSIDE
    )
    _assert_uncontrolled(by_path, custom_codex, scope="home", harness="codex", reason=_HOME_OUTSIDE)
    _assert_uncontrolled(
        by_path, custom_override, scope="home", harness="codex", reason=_HOME_OUTSIDE
    )
    listed = set(by_path)
    assert default_claude.resolve() not in listed
    assert default_settings.resolve() not in listed
    assert default_codex.resolve() not in listed
    assert default_override.resolve() not in listed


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
    assert "does not exist" in chain.error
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
    assert "not a directory" in chain.error
    assert chain.examined_dirs == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists a mode-000 directory regardless")
def test_unreadable_cwd_returns_error_empty_examined_dirs_and_fail(tmp_path: Path):
    """R5 A3: Unreadable cwd (os.listdir raises) is FAIL with error and examined_dirs=[]."""
    home = tmp_path / "home"
    home.mkdir()
    unread = tmp_path / "unread"
    unread.mkdir()
    os.chmod(unread, 0o000)
    try:
        chain = resolve_instruction_chain(unread, home=home, env={}, tracked=_all_tracked)
    finally:
        os.chmod(unread, 0o700)
    assert chain.verdict == "FAIL"
    assert chain.error
    assert "unreadable" in chain.error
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
    assert by_path[doc.resolve()].reason == "no checkout found"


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


@pytest.mark.parametrize("legacy_value", ["", "   ", "\n\t"])
def test_legacy_blank_instruction_chain_is_no_record(db_session: Session, legacy_value: str):
    """AC4: Every blank legacy encoding reads as no record, never empty PASS."""
    ticket = db_session.exec(select(Ticket)).first()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code=f"r-chain-blank-{len(legacy_value)}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        stage_key=ticket.workflow_stage_key or "plan",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    run.instruction_chain_json = legacy_value
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    assert recorded_instruction_chain(run) is None


def test_record_and_read_instruction_chain_round_trip(db_session: Session, tmp_path: Path):
    """R6: record_instruction_chain persists JSON; a real chain reads back unchanged."""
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
