"""Behavioral contract for the AST-union-in-loop source gate."""

import importlib.util
from pathlib import Path

import pytest
from loregarden.testing.lefthook_config import hook_jobs
from tests.repo_paths import OWN_CHECKOUT_ROOT

_CHECKER_PATH = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "py_ast_union_loop_check.py"


@pytest.fixture(scope="module")
def checker():
    """Load the gate once; a missing gate is the expected red baseline."""
    if not _CHECKER_PATH.exists():
        pytest.fail(f"missing source gate: {_CHECKER_PATH}")
    spec = importlib.util.spec_from_file_location("py_ast_union_loop_check", _CHECKER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(tmp_path: Path, source: str, name: str = "sample.py") -> Path:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return path


def test_rejects_inline_ast_union_inside_for_with_location_and_hoist_guidance(tmp_path, checker):
    """AC2/AC3: the gate must not accept the allocation-heavy loop form."""
    path = _write(
        tmp_path,
        """
import ast

for node in tree:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        visit(node)
""",
    )

    findings = checker.violations_in(path, repo=None)

    assert len(findings) == 1
    line, message = findings[0][0], " ".join(str(part) for part in findings[0][1:])
    assert line == 5
    assert "module-level tuple" in message


def test_rejects_multiline_nested_bit_or_inside_while(tmp_path, checker):
    """Nested BitOr and multiline calls must not evade the source-AST matcher."""
    path = _write(
        tmp_path,
        """
import ast

while pending:
    if isinstance(
        node,
        ast.FunctionDef | (ast.AsyncFunctionDef | ast.ClassDef),
    ):
        visit(node)
""",
    )

    findings = checker.violations_in(path, repo=None)

    assert len(findings) == 1
    assert findings[0][0] == 6


def test_rejects_inline_ast_union_inside_async_for(tmp_path, checker):
    """An async walk has the same per-node allocation hazard as a sync walk."""
    path = _write(
        tmp_path,
        """
import ast

async def visit_all(nodes):
    async for node in nodes:
        visit(isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef))
""",
    )

    findings = checker.violations_in(path, repo=None)

    assert len(findings) == 1
    assert findings[0][0] == 6


def test_accepts_same_union_outside_every_loop(tmp_path, checker):
    """AC2/AC3: lexical loop scope, not mere syntax, defines the finding."""
    path = _write(
        tmp_path,
        """
import ast

def is_function(node):
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
""",
    )

    assert checker.violations_in(path, repo=None) == []


@pytest.mark.parametrize(
    "source",
    [
        "value = isinstance(node, ast.FunctionDef)",
        "value = isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)",
        "value = isinstance(node, int | str)",
        "value: ast.FunctionDef | ast.AsyncFunctionDef",
        "NODE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)\n"
        "for node in tree:\n"
        "    value = isinstance(node, NODE_TYPES)",
    ],
)
def test_accepts_non_defect_shapes(tmp_path, checker, source):
    """Out-of-scope one-type, non-AST, annotation, and hoisted forms stay clean."""
    path = _write(tmp_path, f"import ast\n{source}\n")

    assert checker.violations_in(path, repo=None) == []


def test_registered_precommit_job_covers_both_required_trees():
    """AC2: registration must reach tests and loregarden's hook scripts."""
    jobs = hook_jobs(OWN_CHECKOUT_ROOT / "lefthook.yml", "pre-commit")

    job = jobs["py-ast-union-loop"]
    assert (
        job["run"]
        == "bash .lefthook/scripts/server_python.sh .lefthook/scripts/py_ast_union_loop_check.py {staged_files}"
    )
    assert "server/tests/**/*.py" in job["glob"]
    assert ".lefthook/scripts/**/*.py" in job["glob"]


def _could_hold_an_ast_union(source: str) -> bool:
    """False only where the gate cannot find one: it needs the call, a ``|`` and two ``ast`` types."""
    return "isinstance" in source and "|" in source and source.count("ast") >= 2


def test_real_scoped_tree_has_no_in_loop_ast_union_findings(checker):
    """The real-tree backstop must catch leftovers, not only synthetic fixtures.

    It reads every file in both trees. A ``--scope worktree`` run reads only what
    the branch changed, and needs a local ``main`` that a CI clone does not have.
    Only a file whose text could hold the shape is parsed: parsing all of them
    takes longer than the per-test ceiling.
    """
    trees = [OWN_CHECKOUT_ROOT / "server" / "tests", OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"]
    files = {tree: sorted(tree.rglob("*.py")) for tree in trees}
    assert all(files.values()), files

    findings = [
        f"{path.relative_to(OWN_CHECKOUT_ROOT)}:{line}: {message}"
        for paths in files.values()
        for path in paths
        if _could_hold_an_ast_union(path.read_text(encoding="utf-8"))
        for line, message in checker.violations_in(path, repo=None)
    ]

    assert findings == []
