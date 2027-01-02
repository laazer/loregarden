"""Whether a pytest id names a test the file really has, in the class it says.

`named_tests.named_test_exists` looked for the test's name anywhere in the
file, so an id with the wrong class, or with none, resolved. pytest then
collected nothing ("not found in any of [<Module …>]"), which the check before
the gate reported as eight failed criteria on lmkr-deploy-product-54, and two
verifier runs went on spelling.

Only a definite answer refuses an id. A file that does not parse, a test no
`def` in it spells (generated, imported, `test_x = …`), and a class that may
inherit the test are left to the old reading.
"""

from __future__ import annotations

import ast


class _TestPaths(ast.NodeVisitor):
    """Every function as ``(Class, …, name)``, and each class path with whether it has bases.

    Functions inside functions are not visited: pytest cannot collect them.
    """

    def __init__(self) -> None:
        self.functions: list[tuple[str, ...]] = []
        self.classes: dict[tuple[str, ...], bool] = {}
        self._inside: tuple[str, ...] = ()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer = self._inside
        self._inside = (*outer, node.name)
        self.classes[self._inside] = bool(node.bases)
        self.generic_visit(node)
        self._inside = outer

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.functions.append((*self._inside, node.name))

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.functions.append((*self._inside, node.name))


def _id_parts(test_id: str) -> tuple[str, ...]:
    """``path::Class::name[param]`` as ``(Class, name)``."""
    return tuple(part.strip() for part in test_id.split("[", 1)[0].split("::")[1:])


def pytest_ids_named(source: str, test_id: str) -> list[str] | None:
    """The ids in ``source`` that ``test_id`` could have meant; None when it may be right as it is.

    An empty list never comes back: with no `def` of that name to point at,
    this reading knows too little to refuse the id.
    """
    parts = _id_parts(test_id)
    found = _TestPaths()
    try:
        found.visit(ast.parse(source))
    except (SyntaxError, ValueError):
        # silent-ok: an unparseable file is pytest's to report; the caller's literal check stands
        return None
    spelled = [path for path in found.functions if parts and path[-1] == parts[-1]]
    if not spelled or parts in spelled or found.classes.get(parts[:-1]):
        return None
    file = test_id.split("::", 1)[0].strip()
    return ["::".join((file, *path)) for path in spelled]
