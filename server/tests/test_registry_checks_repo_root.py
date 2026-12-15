"""The registry gate grades the checkout it was invoked from.

`registry-checks.sh` runs tests whose fixture is a source tree — `lefthook.yml`,
`.github/workflows/ci.yml`, `.lefthook/scripts/` — all reached through
`tests.repo_paths.REPO_ROOT`, which `LOREGARDEN_REPO_ROOT` overrides. An
orchestration stage inherits that variable from the server process, where it
names the primary checkout. So the gate stood in a ticket's worktree and graded
main: `lg-carry-product-831` blocked three times on `_lefthook_steps() == []`,
a step its own worktree carries and main does not.
"""

from __future__ import annotations

import re

from tests.repo_paths import OWN_CHECKOUT_ROOT, find_repo_root

SCRIPT = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "registry-checks.sh"


def test_the_server_half_pins_the_repo_root_to_the_script_s_own_checkout():
    source = SCRIPT.read_text(encoding="utf-8")

    assert 'LOREGARDEN_REPO_ROOT="$ROOT"' in source, (
        "the pytest invocation must name the checkout the script lives in, or an "
        "inherited LOREGARDEN_REPO_ROOT points the tree-fixture tests at another tree"
    )


def test_the_pin_is_on_the_pytest_invocation_itself():
    source = SCRIPT.read_text(encoding="utf-8")
    invocation = re.search(r"env -u GIT_DIR[^\n]*(?:\\\n[^\n]*)*-m pytest", source)

    assert invocation is not None, "the pytest invocation moved; re-point this assertion"
    assert 'LOREGARDEN_REPO_ROOT="$ROOT"' in invocation.group(0)


def test_an_inherited_root_otherwise_wins_over_the_walk(tmp_path):
    """Why the pin is needed and not belt-and-braces."""
    elsewhere = tmp_path / "other-checkout"
    elsewhere.mkdir()
    (elsewhere / "lefthook.yml").write_text("", encoding="utf-8")
    here = tmp_path / "worktree" / "server" / "tests"
    here.mkdir(parents=True)
    (here.parents[1] / "lefthook.yml").write_text("", encoding="utf-8")

    resolved = find_repo_root(here, environ={"LOREGARDEN_REPO_ROOT": str(elsewhere)})

    assert resolved == elsewhere.resolve()
    assert find_repo_root(here, environ={}) == here.parents[1].resolve()
