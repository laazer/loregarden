"""Whether a verify command's output says its own program never loaded.

A runner that cannot load exits like a suite that failed: node's
MODULE_NOT_FOUND and Python's missing `-m` module both exit 1. Land verification
called every nonzero exit FAILED, so an install that never finished became "the
tests failed", armed a repair turn against code nobody had run, and stood until
a tip moved (lg-build-verification-2758: "Cannot find module
'.../client/node_modules/.bin/jest'").

Each signal here names the command's own program or the binary its toolchain
installs, never a module the code under test imports. Those read differently: a
test's failed import quotes a module name (`No module named 'x'`, `Cannot find
module 'x'`), and that is the code's failure to report, not the machine's.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

#: node failing to load an installed binary: `npm test` reaching a `jest` the
#: install never put in `node_modules/.bin`.
_NODE_BIN_MISSING = re.compile(
    r"Cannot find module '(?P<path>[^']*[/\\]node_modules[/\\]\.bin[/\\](?P<name>[^'/\\]+))'"
)
#: uv naming the program it was asked to run and could not start.
_UV_SPAWN_FAILED = re.compile(r"Failed to spawn: `(?P<name>[^`]+)`")


def never_started(argv: Sequence[str], output: str) -> str | None:
    """What the command could not load, in words for the receipt; None when it ran."""
    found = _NODE_BIN_MISSING.search(output)
    if found:
        return (
            f"`{found['name']}` is not installed ({found['path']} is missing); "
            "run `npm ci` where its package.json is"
        )
    module = _run_module(argv)
    # `python -m pytest` with no pytest says so on a line of its own, after the
    # interpreter's path and unquoted; an import inside the code quotes the name.
    interpreter_said = rf"^\S*python[\w.]*: No module named {re.escape(module)}\s*$"
    if module and re.search(interpreter_said, output, re.MULTILINE):
        return f"`{module}` is not installed in the interpreter the command runs"
    spawned = _UV_SPAWN_FAILED.search(output)
    if spawned:
        return f"`{spawned['name']}` is not installed in the environment uv runs"
    return None


def _run_module(argv: Sequence[str]) -> str:
    for flag, value in zip(argv, argv[1:], strict=False):
        if flag == "-m":
            return value
    return ""
