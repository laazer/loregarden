#!/usr/bin/env python3
"""Reject inline AST PEP 604 unions in lexical loop bodies.

An inline ``isinstance(node, ast.A | ast.B)`` constructs a union object for
each iteration.  Module-level tuples keep the node-type set reusable while
preserving the same ``isinstance`` semantics.
"""

import ast
import sys
from pathlib import Path
from typing import Optional

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from gate_python_guard import require_supported_python  # noqa: E402

require_supported_python(Path(__file__).name)

from gate_entry import report_findings, run_gate  # noqa: E402
from precommit_git_diff import (  # noqa: E402
    GateInvocation,
    UnexaminableFileError,
    parse_python_source,
    read_source_text,
)
from py_organization_check import python_files_except  # noqa: E402


def _is_graded(path: Path) -> bool:
    parts = path.parts
    return "tests" in parts or (len(parts) >= 2 and parts[-2:] == (".lefthook", "scripts"))


def _ast_types(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.BinOp):  # py-org: allow-isinstance - AST visitor dispatch
        if not isinstance(node.op, ast.BitOr):  # py-org: allow-isinstance - AST visitor dispatch
            return []
        return _ast_types(node.left) + _ast_types(node.right)
    if (
        isinstance(node, ast.Attribute)  # py-org: allow-isinstance - AST visitor dispatch
        and isinstance(node.value, ast.Name)  # py-org: allow-isinstance - AST visitor dispatch
        and node.value.id == "ast"
    ):
        return [node]
    return []


def _contains_ast_union(node: ast.expr) -> bool:
    if isinstance(node, ast.BinOp):  # py-org: allow-isinstance - AST visitor dispatch
        if not isinstance(node.op, ast.BitOr):  # py-org: allow-isinstance - AST visitor dispatch
            return False
        types = _ast_types(node)
        return len(types) >= 2
    return False


class _LoopUnionVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.loop_depth = 0
        self.findings: list[tuple[int, str]] = []

    def _visit_loop_body(
        self, node: ast.For | ast.AsyncFor | ast.While, body: list[ast.stmt]
    ) -> None:
        self.loop_depth += 1
        for statement in body:
            self.visit(statement)
        self.loop_depth -= 1
        for statement in node.orelse:
            self.visit(statement)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.target)
        self.visit(node.iter)
        self._visit_loop_body(node, node.body)

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        self.visit(node.test)
        self._visit_loop_body(node, node.body)

    def visit_Call(self, node: ast.Call) -> None:
        if (
            self.loop_depth
            and isinstance(node.func, ast.Name)  # py-org: allow-isinstance - AST visitor dispatch
            and node.func.id == "isinstance"
            and len(node.args) >= 2
            and _contains_ast_union(node.args[1])
        ):
            self.findings.append(
                (
                    node.lineno + int(node.end_lineno > node.lineno),
                    "inline AST union in a loop; hoist the node types to a module-level tuple",
                )
            )
        self.generic_visit(node)


def violations_in(path: Path, *, repo: Optional[Path]) -> list[tuple[int, str]]:
    source = read_source_text(path, repo=repo)
    try:
        tree = parse_python_source(source, path)
    except SyntaxError as exc:
        raise UnexaminableFileError(
            f"{path}:{exc.lineno}: this run could not parse it, so it cannot be reported clean ({exc.msg})"
        ) from exc
    visitor = _LoopUnionVisitor()
    visitor.visit(tree)
    return visitor.findings


def _check(invocation: GateInvocation) -> int:
    run = invocation.scope(python_files_except(lambda path: not _is_graded(path)))
    if not run.files:
        return 0
    failures = [
        f"   {path}:{line}: {message}"
        for path in run.files
        for line, message in violations_in(path, repo=run.repo)
    ]
    return report_findings(
        invocation.label,
        failures,
        passed="AST union loop check passed.",
        headline="Inline AST union inside a loop:",
        why="isinstance builds a fresh union object for each loop iteration.",
    )


def main(argv: list[str]) -> int:
    return run_gate(argv, _check)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
