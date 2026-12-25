"""The checkout's own copy of the "PR fix coverage" check, loaded by path.

One home for one question: *where is the script, and how is it loaded*. Two
callers need it — `fix_coverage_pointers`, which asks it which files a Re-entry
reference is broken by, and `fix_coverage_pointer_invariant`, which asks it
which of a workspace's recorded references no longer resolve — and a second
copy of this loader would let the two disagree about which checkout answered.

Keeping it out of `fix_coverage_pointers` also keeps that module's own rule
visible: it touches no `is_file`, no `ast.parse` and no `def` pattern, so
nothing there can quietly become a second answer to "does this reference
resolve" (`test_the_resolver_never_decides_whether_a_reference_resolves`).
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType

logger = logging.getLogger(__name__)

#: The check, relative to a checkout root, as `fix_coverage_proof` runs it.
CHECK_SCRIPT = Path(".github") / "scripts" / "pr_fix_coverage_check.py"
#: The name it is registered under; the module is keyed by the file it was
#: loaded from, so two checkouts cannot share one copy.
_CHECK_MODULE = "pr_fix_coverage_check"


def load_check(root: Path) -> ModuleType | None:
    """``root``'s own copy of the PR check, or None when it holds none.

    Loaded by file path, as `fix_coverage.load_refs` loads the shared parser:
    `.github/scripts/` is not importable from the installed package, and the
    copy that answers must be the one the checkout being judged holds. A
    workspace that is not loregarden has no such check, and running none there
    is its configuration, not a failure.
    """
    path = root / CHECK_SCRIPT
    cached = sys.modules.get(_CHECK_MODULE)
    if cached is not None and vars(cached).get("__file__") == str(path):
        return cached
    spec = importlib.util.spec_from_file_location(_CHECK_MODULE, path)
    if not path.is_file() or spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (SyntaxError, OSError, ImportError) as exc:
        logger.warning("%s could not be loaded, so nothing can be asked of it: %s", path, exc)
        return None
    sys.modules[_CHECK_MODULE] = module
    return module
