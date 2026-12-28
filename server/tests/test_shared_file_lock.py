"""Behavioral tests for hold_shared_file disjointness key and writer conformance (R9-R10).

Spec: artifact 79d992b3 (lg-carry-product-3423).
"""

from __future__ import annotations

import ast
import errno
import hashlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import Workspace
from loregarden.services import workspace_bootstrap, workspace_integration
from loregarden.services.shared_file_lock import (
    SharedFileBusy,
    SharedFileKey,
    SharedFileUnavailable,
    hold_shared_file,
)
from loregarden.services.workspace_integration import Installer, InstallerError
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.worktree_helpers import git, make_repo

# ---------------------------------------------------------------------------
# R9: hold_shared_file primitive
# ---------------------------------------------------------------------------


def test_hold_shared_file_yields_key_and_lock_file_survives_release(tmp_path: Path):
    """R9: Key is sha256(realpath(path)); lock file is under <git-common-dir>/loregarden-write-locks and never unlinked."""
    repo = make_repo(tmp_path / "repo")
    target = repo / "AGENTS.md"
    target.write_text("# agents\n", encoding="utf-8")
    expected_key = hashlib.sha256(os.path.realpath(target).encode("utf-8")).hexdigest()

    with hold_shared_file(target, holder="test-holder-1") as key:
        assert isinstance(key, SharedFileKey)
        assert key.key == expected_key
        assert Path(key.path).resolve() == target.resolve()

    lock_file = repo / ".git" / "loregarden-write-locks" / f"{expected_key}.lock"
    assert lock_file.is_file(), "lock file must survive release (no unlink race)"


def test_second_acquire_same_process_raises_shared_file_busy(tmp_path: Path):
    """R9: Second acquire of the same file in the same process raises SharedFileBusy with key, path, holder."""
    repo = make_repo(tmp_path / "repo")
    target = repo / "AGENTS.md"
    target.write_text("# agents\n", encoding="utf-8")

    with hold_shared_file(target, holder="holder-alpha") as first:
        with pytest.raises(SharedFileBusy) as exc_info:
            with hold_shared_file(target, holder="holder-beta"):
                pass
        err = exc_info.value
        assert err.key == first.key
        assert "holder-alpha" in str(err)
        assert first.key in str(err)


def test_cross_process_contention_and_killed_holder_releases_lock(tmp_path: Path):
    """R9: Another process holding the lock causes SharedFileBusy; killing it frees the key."""
    repo = make_repo(tmp_path / "repo")
    target = repo / "lefthook.yml"
    target.write_text("pre-commit:\n  commands: {}\n", encoding="utf-8")

    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from loregarden.services.shared_file_lock import hold_shared_file\n"
        "with hold_shared_file(Path(sys.argv[1]), holder='subproc-holder'):\n"
        "    print('LOCKED', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(target)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = proc.stdout.readline().strip()
        assert ready == "LOCKED", f"subprocess failed to lock: {proc.stderr.read()}"
        with pytest.raises(SharedFileBusy) as exc_info:
            with hold_shared_file(target, holder="parent-holder"):
                pass
        assert "subproc-holder" in str(exc_info.value)
    finally:
        proc.kill()
        proc.wait(timeout=5)

    # After the holder is killed, the OS releases flock and re-acquiring succeeds.
    with hold_shared_file(target, holder="after-kill") as key:
        assert key.key


def test_different_files_and_same_relative_path_in_two_worktrees_both_granted(tmp_path: Path):
    """R9: Different files and same relative path in two worktrees do not contend."""
    primary = make_repo(tmp_path / "primary")
    (primary / "AGENTS.md").write_text("# a\n", encoding="utf-8")
    (primary / "lefthook.yml").write_text("pre-commit:\n  commands: {}\n", encoding="utf-8")
    git(primary, "add", "AGENTS.md", "lefthook.yml")
    git(primary, "commit", "-m", "seed")

    wt = tmp_path / "wt"
    git(primary, "worktree", "add", "-b", "wt-lock-test", str(wt))

    with hold_shared_file(primary / "AGENTS.md", holder="h1") as k1:
        with hold_shared_file(primary / "lefthook.yml", holder="h2") as k2:
            with hold_shared_file(wt / "AGENTS.md", holder="h3") as k3:
                assert len({k1.key, k2.key, k3.key}) == 3


def test_flock_unsupported_raises_shared_file_unavailable(tmp_path: Path):
    """R9: A filesystem refusing flock raises SharedFileUnavailable rather than proceeding unlocked."""
    repo = make_repo(tmp_path / "repo")
    target = repo / "AGENTS.md"
    target.write_text("# a\n", encoding="utf-8")

    with mock.patch("fcntl.flock", side_effect=OSError(errno.EOPNOTSUPP, "not supported")):
        with pytest.raises(SharedFileUnavailable):
            with hold_shared_file(target, holder="h1"):
                pass


def test_path_outside_git_checkout_raises_shared_file_unavailable(tmp_path: Path):
    """R9: A path outside any git checkout raises SharedFileUnavailable."""
    orphan = tmp_path / "no_repo" / "AGENTS.md"
    orphan.parent.mkdir()
    orphan.write_text("# orphan\n", encoding="utf-8")

    with pytest.raises(SharedFileUnavailable):
        with hold_shared_file(orphan, holder="h1"):
            pass


# ---------------------------------------------------------------------------
# R10: Writer integration (install, _seed_hook_config, _unseed_hook_config)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("installer", "filename"),
    [
        (Installer.HOOKS, "lefthook.yml"),
        (Installer.DOCS, "AGENTS.md"),
    ],
)
def test_workspace_integration_install_refuses_busy_file_and_leaves_unchanged(
    tmp_path: Path, installer: Installer, filename: str
):
    """R10: install() fails with InstallerError naming key and holder and leaves file unchanged."""
    repo = make_repo(tmp_path / "ws_repo")
    target = repo / filename
    original = "# original content\n"
    target.write_text(original, encoding="utf-8")
    ws = Workspace(slug="lock-test-ws", name="Lock Test", repo_path=str(repo))

    with hold_shared_file(target, holder="other-writer") as held:
        with pytest.raises(InstallerError) as exc_info:
            workspace_integration.install(ws, installer)
        msg = str(exc_info.value)
        assert held.key in msg
        assert "other-writer" in msg

    assert target.read_text(encoding="utf-8") == original


def test_seed_hook_config_refuses_busy_file_and_leaves_absent(tmp_path: Path):
    """R10: _seed_hook_config holds hold_shared_file and refuses when busy."""
    repo = make_repo(tmp_path / "seed_repo")
    target = repo / "lefthook.yml"

    with hold_shared_file(target, holder="seeder-holder"):
        with pytest.raises(InstallerError):
            workspace_bootstrap._seed_hook_config(repo)

    assert not target.exists()


def test_seed_hook_config_busy_fails_with_installer_error_naming_key_and_holder(tmp_path: Path):
    """R10: a busy key fails the seed write with an InstallerError, like install()."""
    repo = make_repo(tmp_path / "seed_repo_strict")
    target = repo / "lefthook.yml"

    with hold_shared_file(target, holder="seeder-holder") as held:
        with pytest.raises(InstallerError) as exc_info:
            workspace_bootstrap._seed_hook_config(repo)
        msg = str(exc_info.value)
        assert held.key in msg
        assert "seeder-holder" in msg

    assert not target.exists()


def test_a_busy_seed_key_fails_the_blocks_rung_instead_of_escaping(tmp_path: Path):
    """R10: the busy seed's InstallerError becomes a FAILED rung, so the ladder still reports."""
    repo = make_repo(tmp_path / "blocks_repo")
    target = repo / "lefthook.yml"
    ws = Workspace(slug="blocks-lock-ws", name="Blocks Lock", repo_path=str(repo))

    with hold_shared_file(target, holder="seeder-holder") as held:
        outcome = workspace_bootstrap._blocks(ws, repo)

    assert outcome.state is workspace_bootstrap.StepState.FAILED
    assert held.key in outcome.detail
    assert "seeder-holder" in outcome.detail
    assert not target.exists()


# ---------------------------------------------------------------------------
# R10: AST conformance walk over server/loregarden/**/*.py
# ---------------------------------------------------------------------------

SHARED_INSTRUCTION_TOKENS = (
    "lefthook.yml",
    "AGENTS.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    ".mcp.json",
    "TARGET_FILE",
    "HOOK_CONFIG_FILE",
)

WRITE_METHODS = frozenset({"write_text", "write_bytes", "unlink"})

# Reasoned exemption table (spec R10): (relative path, function name) -> reason
EXEMPT_WRITERS: dict[tuple[str, str], str] = {
    (
        "server/loregarden/services/workspace_repository.py",
        "_populate",
    ): "writes into a directory this call created or verified empty with no commit yet",
}


@pytest.fixture(scope="module", name="candidate_source_files")
def candidate_source_files_fixture() -> list[tuple[str, ast.Module]]:
    """Read server/loregarden/**/*.py once; only ast.parse files mentioning a shared token."""
    pkg_root = OWN_CHECKOUT_ROOT / "server" / "loregarden"
    parsed: list[tuple[str, ast.Module]] = []
    for py_file in sorted(pkg_root.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        if not any(tok in text for tok in SHARED_INSTRUCTION_TOKENS):
            continue
        rel = py_file.relative_to(OWN_CHECKOUT_ROOT).as_posix()
        parsed.append((rel, ast.parse(text, filename=rel)))
    return parsed


def _is_hold_shared_file_with(node: ast.With) -> bool:
    for item in node.items:
        ctx = item.context_expr
        if isinstance(ctx, ast.Call):
            fn = ctx.func
            name = (
                fn.id
                if isinstance(fn, ast.Name)
                else (fn.attr if isinstance(fn, ast.Attribute) else "")
            )
            if name == "hold_shared_file":
                return True
    return False


def _expr_mentions_shared(
    node: ast.AST, shared_vars: set[str], returning_shared: set[str] = frozenset()
) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if any(tok in sub.value for tok in SHARED_INSTRUCTION_TOKENS):
                return True
        if isinstance(sub, ast.Name) and (
            sub.id in SHARED_INSTRUCTION_TOKENS
            or sub.id in shared_vars
            or sub.id in returning_shared
        ):
            return True
    return False


def _bound_names(target: ast.AST) -> list[str]:
    """Every plain name a binding target binds, tuple and list targets included."""
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


def _param_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    a = fn.args
    return [p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)]


_FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef


def _index_functions(nodes: list[ast.AST]) -> dict[str, _FunctionDef]:
    return {fn.name: fn for fn in nodes if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _index_return_owners(functions: dict[str, _FunctionDef]) -> dict[int, str]:
    """Which function each `return` belongs to, resolved once.

    Asking per pass would re-walk every function on every pass of the fixed
    point below, which pushed this test past the stage's own 2s budget.
    """
    owner_of_return: dict[int, str] = {}
    for fn in functions.values():
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Return):
                owner_of_return.setdefault(id(sub), fn.name)
    return owner_of_return


def _names_bound_from_shared(stmt: ast.AST, mentions: Callable[[ast.AST], bool]) -> list[str]:
    """Names `stmt` binds from a shared path, by assignment or by iteration."""
    # x = root / CLAUDE_MD
    if isinstance(stmt, ast.Assign) and mentions(stmt.value):
        return [name for tgt in stmt.targets for name in _bound_names(tgt)]
    # for name in seeded: ...  /  [... for n in (HOOK_CONFIG_FILE,)]
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.comprehension)) and mentions(stmt.iter):
        return _bound_names(stmt.target)
    return []


def _function_returning_shared(
    stmt: ast.AST, owner_of_return: dict[int, str], mentions: Callable[[ast.AST], bool]
) -> str | None:
    """The function whose `return` hands a shared path back: `return (HOOK_CONFIG_FILE,)`."""
    if isinstance(stmt, ast.Return) and stmt.value is not None and mentions(stmt.value):
        return owner_of_return.get(id(stmt))
    return None


def _params_bound_from_shared(
    stmt: ast.AST,
    functions: dict[str, _FunctionDef],
    mentions: Callable[[ast.AST], bool],
) -> list[str]:
    """Parameters a same-module call site hands a shared path to.

    `_unseed_hook_config(root, seeded)` is what binds that callee's `seeded`.
    """
    if not isinstance(stmt, ast.Call) or not isinstance(stmt.func, ast.Name):
        return []
    callee = functions.get(stmt.func.id)
    if callee is None:
        return []
    params = _param_names(callee)
    bound = [
        params[index]
        for index, arg in enumerate(stmt.args)
        if index < len(params) and mentions(arg)
    ]
    bound += [kw.arg for kw in stmt.keywords if kw.arg in params and mentions(kw.value)]
    return bound


def _collect_shared_vars(node: ast.AST) -> set[str]:
    """Every name in `node` that holds a shared instruction/config file path.

    Shared-ness is not only bound by `x = root / CLAUDE_MD`: a path can arrive
    through a loop or comprehension target, or as a parameter a sibling function
    is handed. Each of those is a way a writer hides from this walk, so each
    propagates, to a fixed point — a later statement can make an earlier one
    shared. Pass the whole module to follow a path across its functions.
    """
    shared: set[str] = set()
    returning_shared: set[str] = set()
    nodes = list(ast.walk(node))
    functions = _index_functions(nodes)
    owner_of_return = _index_return_owners(functions)

    def mentions(expr: ast.AST) -> bool:
        return _expr_mentions_shared(expr, shared, returning_shared)

    changed = True
    while changed:
        before = (len(shared), len(returning_shared))
        for stmt in nodes:
            shared.update(_names_bound_from_shared(stmt, mentions))
            owner = _function_returning_shared(stmt, owner_of_return, mentions)
            if owner is not None:
                returning_shared.add(owner)
            shared.update(_params_bound_from_shared(stmt, functions, mentions))
        changed = (len(shared), len(returning_shared)) != before
    return shared


def _find_unlocked_shared_writes(
    node: ast.AST,
    *,
    rel: str,
    fn_name: str,
    shared_vars: set[str],
    inside_lock: bool,
    violations: list[str],
) -> None:
    now_locked = inside_lock or (isinstance(node, ast.With) and _is_hold_shared_file_with(node))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITE_METHODS
        and _expr_mentions_shared(node.func.value, shared_vars)
        and not now_locked
    ):
        violations.append(f"{rel}:{node.lineno} in {fn_name}()")
    for child in ast.iter_child_nodes(node):
        _find_unlocked_shared_writes(
            child,
            rel=rel,
            fn_name=fn_name,
            shared_vars=shared_vars,
            inside_lock=now_locked,
            violations=violations,
        )


def test_every_shared_instruction_file_writer_holds_shared_file_lock(
    candidate_source_files: list[tuple[str, ast.Module]],
):
    """R10: Every write_text/write_bytes/unlink on a shared instruction/config file is inside hold_shared_file or exempt."""
    violations: list[str] = []

    for rel, tree in candidate_source_files:
        shared_vars = _collect_shared_vars(tree)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if (rel, fn.name) in EXEMPT_WRITERS:
                continue

            _find_unlocked_shared_writes(
                fn,
                rel=rel,
                fn_name=fn.name,
                shared_vars=shared_vars,
                inside_lock=False,
                violations=violations,
            )

    assert not violations, (
        "Shared instruction/config file writer(s) outside `with hold_shared_file(...)`:\n"
        + "\n".join(violations)
    )


def _detected_shared_write_lines(tree: ast.AST, fn_name: str) -> list[int]:
    """Every write/unlink site the conformance walk's path recognition can see in `fn_name`."""
    found: list[int] = []
    shared_vars = _collect_shared_vars(tree)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name != fn_name:
            continue
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in WRITE_METHODS
                and _expr_mentions_shared(node.func.value, shared_vars)
            ):
                found.append(node.lineno)
    return found


# The spec's R10 census rows that write in Python (install() writes through a shell
# script, so the walk cannot see it). Each must be visible to the conformance walk,
# or removing its `with hold_shared_file(...)` would pass silently.
CENSUS_PYTHON_WRITERS = (
    ("server/loregarden/services/workspace_bootstrap.py", "_seed_hook_config"),
    ("server/loregarden/services/workspace_bootstrap.py", "_unseed_hook_config"),
    ("server/loregarden/services/workspace_repository.py", "_populate"),
)


@pytest.mark.parametrize(("rel", "fn_name"), CENSUS_PYTHON_WRITERS)
def test_conformance_walk_sees_every_census_python_writer(rel: str, fn_name: str):
    """R10: the walk must detect each census writer, or its lock could be removed unnoticed."""
    tree = ast.parse((OWN_CHECKOUT_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
    assert _detected_shared_write_lines(tree, fn_name), (
        f"conformance walk cannot see any shared write in {rel}::{fn_name}() — "
        "a writer it cannot see is a writer it cannot hold to the key"
    )


@pytest.mark.parametrize(
    ("label", "source"),
    [
        (
            "for-loop target",
            "def w(root):\n"
            "    for name in (HOOK_CONFIG_FILE,):\n"
            "        path = root / name\n"
            "        path.unlink()\n",
        ),
        (
            "comprehension target",
            "def w(root):\n    [(root / n).unlink() for n in (HOOK_CONFIG_FILE,)]\n",
        ),
    ],
)
def test_conformance_walk_sees_shared_writes_bound_outside_an_assign(label: str, source: str):
    """R10 (class): a shared path bound by a loop or comprehension target is still a writer."""
    tree = ast.parse(
        f"HOOK_CONFIG_FILE = 'lefthook.yml'\n{source}", filename=f"synthetic_{label}.py"
    )
    assert _detected_shared_write_lines(tree, "w"), (
        f"conformance walk is blind to a shared write via a {label}; "
        "_collect_shared_vars only inspects ast.Assign"
    )
