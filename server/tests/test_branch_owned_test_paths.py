"""A test must read the files its own branch changed, not another checkout's.

`tests.repo_paths.REPO_ROOT` honours `LOREGARDEN_REPO_ROOT`, and the check that
settles acceptance criteria before the gate runs with that variable naming the
PRIMARY checkout while `cwd` is the ticket's worktree. A test module that
resolves a file THIS BRANCH changed through `REPO_ROOT` therefore exercises
main's copy of it: the branch's behaviour is invisible, and the module either
fails for a reason that cannot be reproduced in the worktree or — worse —
passes while reading code that does not contain the change.

`repo_paths.OWN_CHECKOUT_ROOT` is the same walk with the override ignored, and
is what a branch-owned file must come from.

Exercised by running the suite under test as a subprocess against a checkout
that is identical to this one except for the single script those tests drive.
A module that reads its own branch's files cannot notice the difference; one
that follows the override reads the wrong script and goes red.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

#: The suite whose subject is a script this branch changed, so its result must
#: not depend on which checkout `LOREGARDEN_REPO_ROOT` happens to name.
SUITE_OVER_A_BRANCH_OWNED_FILE = "tests/test_sandbox_script.py"

#: The script those suites copy into their fake checkouts. Replaced by a stub in
#: the decoy checkout, so following the override is observable.
DIVERGING_SCRIPT = Path("scripts") / "sandbox.sh"

STUB_SCRIPT = (
    "#!/usr/bin/env bash\n# another checkout's sandbox.sh, without this branch's change\nexit 0\n"
)


def _decoy_checkout(tmp_path: Path) -> Path:
    """A checkout mirroring this one, whose `scripts/sandbox.sh` is a stub.

    Built from symlinks so nothing is copied: it has to satisfy everything the
    suites' own conftest reads (`.lefthook/scripts/`, `server/`, `client/`) and
    be accepted by `find_repo_root`, which requires a `lefthook.yml`.
    """
    root = tmp_path / "other-checkout"
    root.mkdir()
    for entry in OWN_CHECKOUT_ROOT.iterdir():
        if entry.name != DIVERGING_SCRIPT.parts[0]:
            (root / entry.name).symlink_to(entry)

    scripts = root / DIVERGING_SCRIPT.parts[0]
    scripts.mkdir()
    for entry in (OWN_CHECKOUT_ROOT / DIVERGING_SCRIPT.parts[0]).iterdir():
        if entry.name != DIVERGING_SCRIPT.name:
            (scripts / entry.name).symlink_to(entry)
    stub = root / DIVERGING_SCRIPT
    stub.write_text(STUB_SCRIPT)
    stub.chmod(0o755)

    assert (root / "lefthook.yml").is_file(), "the decoy must be accepted as a checkout"
    return root


@pytest.mark.slow(
    reason="it runs the 13-test suite under test as a nested pytest session; "
    "the cost is that suite's, and sampling fewer of its tests would leave the "
    "override unchecked for the rest"
)
def test_the_sandbox_suite_ignores_the_repo_root_override(tmp_path: Path) -> None:
    """The defect: these suites read `scripts/sandbox.sh` through `REPO_ROOT`.

    With the override naming the decoy they drive its stub instead of this
    branch's script, and every assertion about the node refusal reads an empty
    stderr. That is exactly what the pre-gate criteria check reported for
    lg-carry-product-1383 twice, against a suite that is green in the worktree.
    """
    env = dict(os.environ)
    env["LOREGARDEN_REPO_ROOT"] = str(_decoy_checkout(tmp_path))

    suite = SUITE_OVER_A_BRANCH_OWNED_FILE
    result = subprocess.run(
        [sys.executable, "-m", "pytest", suite, "-q", "-p", "no:randomly"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(OWN_CHECKOUT_ROOT / "server"),
        timeout=900,
    )

    assert result.returncode == 0, (
        f"{suite} changes its answer when LOREGARDEN_REPO_ROOT names another checkout, "
        "so it reads that checkout's files instead of the ones this branch changed. "
        "Resolve the branch's own files from tests.repo_paths.OWN_CHECKOUT_ROOT.\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-2000:]}"
    )
