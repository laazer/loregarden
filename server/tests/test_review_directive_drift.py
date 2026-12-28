"""The catalog and the gates the repo actually runs cannot drift apart (R1, R7).

The `registry` pytest marker: the fixture is the source tree, so neither
pre-push's import-graph selection nor `--changedSince` reaches it from the
file you changed. It is listed in `.lefthook/scripts/registry-checks.sh`'s
pytest half — which is why R7 exists: that script does not currently route
`lefthook.yml` or `.lefthook/scripts/*`, so without R7 this file would never
run on the one commit it is for, the commit that adds a gate.

The tree is read once per module, and only the two files named.
"""

from __future__ import annotations

import pytest
from loregarden.services.review_directive import catalog as cat
from loregarden.services.review_directive import inventory as inv
from tests.repo_paths import OWN_CHECKOUT_ROOT

# OWN_CHECKOUT_ROOT, not REPO_ROOT: every repo file read here — the catalog's
# threshold locator, `lefthook.yml`, `.lefthook/scripts/registry-checks.sh`,
# `code_review_rules_v1.md`, `CLAUDE.md` — is one THIS BRANCH adds or edits.
# Through REPO_ROOT a run that inherits `LOREGARDEN_REPO_ROOT` naming the
# primary checkout (the stage gates do, with cwd in the ticket's worktree)
# reads a tree without those edits, and the assertions fail on files that are
# present and correct beside them. See tests/repo_paths.py.


# This module's fixture is the source tree, so pre-commit's registry checks are
# where it belongs: a catalog/gate drift fails at the commit that introduces it.
pytestmark = pytest.mark.registry

REGISTRY_CHECKS = ".lefthook/scripts/registry-checks.sh"
LEFTHOOK = "lefthook.yml"

#: The two patterns R7 adds to `registry-checks.sh`'s `case` list, and the same
#: two the `registry-checks` job's own glob has to admit.
R7_PATTERNS = ("lefthook.yml", ".lefthook/scripts/")


@pytest.fixture(scope="module")
def registry_checks_text() -> str:
    return (OWN_CHECKOUT_ROOT / REGISTRY_CHECKS).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def lefthook_text() -> str:
    return (OWN_CHECKOUT_ROOT / LEFTHOOK).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def inventory() -> inv.GateInventory:
    return inv.gate_inventory(OWN_CHECKOUT_ROOT)


# ---------------------------------------------------------------------------
# R1 — the inventory is real before anything is compared against it.
# ---------------------------------------------------------------------------


def test_the_gate_inventory_is_non_empty_in_both_halves(inventory):
    """R1.d, asserted BEFORE the comparison below and not inside it. A broken
    parse of either half makes every later assertion pass on an empty set — a
    gate that examined nothing and exited 0."""
    assert inventory.dispatcher, "workspace-gates.sh --list named no gates"
    assert inventory.jobs, "lefthook.yml's pre-commit checks group named no jobs"


def test_the_inventory_names_the_gates_this_tree_actually_ships(inventory):
    """Anchors the parse to this tree rather than to its own output. These four
    are in different halves and different languages, so a parser that silently
    keeps only one shape fails here."""
    assert "py_silent_except_check.py" in inventory.dispatcher
    assert "ts_duplicate_block_check.py" in inventory.dispatcher
    assert "registry-checks" in inventory.jobs
    assert "ts-unreachable" in inventory.jobs


def test_the_catalog_and_the_tree_do_not_drift(inventory):
    """R1.b. The list this guards grew by two rows in the 17 days between this
    ticket's two plans, so the drift it exists to stop has already happened."""
    assert inv.catalog_drift(OWN_CHECKOUT_ROOT, inventory=inventory) == []


def test_a_gate_the_catalog_does_not_name_is_reported(inventory):
    """R1.c, first direction. The real case: someone adds a row to `GATES=()`
    and the directive keeps telling reviewers the old list."""
    extra = inv.GateInventory(
        dispatcher=(*inventory.dispatcher, "py_fake_check.py"), jobs=inventory.jobs
    )

    drift = inv.catalog_drift(OWN_CHECKOUT_ROOT, inventory=extra)

    assert any("py_fake_check.py" in line for line in drift), drift


def test_a_catalog_row_naming_no_real_gate_is_reported(inventory):
    """R1.c, second direction, and the one a one-way check misses: a gate is
    deleted or renamed and the directive goes on silencing a lane on its behalf,
    which is strictly worse than naming a gate that does not exist."""
    dropped = cat.GATE_COVERAGE[0].gate_key
    thinned = inv.GateInventory(
        dispatcher=tuple(g for g in inventory.dispatcher if g != dropped),
        jobs=tuple(j for j in inventory.jobs if j != dropped),
    )

    drift = inv.catalog_drift(OWN_CHECKOUT_ROOT, inventory=thinned)

    assert any(dropped in line for line in drift), drift


def test_drift_lines_say_which_direction_each_one_is(inventory):
    """A drift report that names a gate and not the direction leaves the reader
    to guess whether to add a row or delete one. Both wordings must exist."""
    extra = inv.GateInventory(
        dispatcher=(*inventory.dispatcher, "py_fake_check.py"), jobs=inventory.jobs
    )
    thinned = inv.GateInventory(dispatcher=(), jobs=inventory.jobs)

    assert inv.catalog_drift(OWN_CHECKOUT_ROOT, inventory=extra) != inv.catalog_drift(
        OWN_CHECKOUT_ROOT, inventory=thinned
    )


def test_every_catalog_row_carries_a_stable_gate_key_and_an_origin():
    """R1's join key. `out_of_scope` promises the enforcement follow-up
    (lg-code-knowledge-3505) can join on `gate_key`; a duplicate key makes that
    join ambiguous, and an untagged origin renders loregarden's 26 jobs into a
    workspace that runs none of them."""
    keys = [row.gate_key for row in cat.GATE_COVERAGE]

    assert len(keys) == len(set(keys)), [k for k in keys if keys.count(k) > 1]
    assert all(row.gate_key.strip() for row in cat.GATE_COVERAGE)
    origins = {row.origin for row in cat.GATE_COVERAGE}
    assert origins == {cat.GateOrigin.DISPATCHER, cat.GateOrigin.LOREGARDEN}, origins


def test_an_unparseable_lefthook_file_keeps_the_dispatcher_half_and_says_so(tmp_path):
    """R1's stated fallback. The failure mode it replaces: a `yaml` error caught
    into `jobs=()`, which the drift check then reports as 26 missing gates — or,
    worse, which a renderer prints as "no gates apply to this lane"."""
    broken = tmp_path / "repo"
    (broken / ".lefthook" / "scripts").mkdir(parents=True)
    (broken / "lefthook.yml").write_text("pre-commit: [ this is not: valid\n", encoding="utf-8")

    result = inv.gate_inventory(broken)

    assert result.dispatcher, "the dispatcher half was dropped with the broken file"
    assert result.jobs == ()
    assert result.notes, "nothing said the lefthook half could not be read"


# ---------------------------------------------------------------------------
# R7 — the check fires on the commit that adds a gate.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pattern", R7_PATTERNS)
def test_registry_checks_routes_the_gate_files_into_its_server_arm(registry_checks_text, pattern):
    """R7.a/b. Asserted inside the `case` list, not anywhere in the file: the
    patterns appear in this script's own header comment too, so a whole-file
    substring check passes today and proves nothing."""
    loop = registry_checks_text.split('for f in "$@"', 1)[1].split("done", 1)[0]

    assert pattern in loop, f"{pattern} is not routed by {REGISTRY_CHECKS}"
    assert "server=1" in loop


def test_the_two_patterns_land_in_the_arm_that_runs_pytest_not_the_client_one(
    registry_checks_text,
):
    """The mutation that satisfies the test above and changes nothing: route the
    two patterns to `client=1`. The registry tests that grade `lefthook.yml` are
    pytest, so a client-only route runs jest over them and reports green."""
    loop = registry_checks_text.split('for f in "$@"', 1)[1].split("done", 1)[0]
    arms = {}
    for line in loop.splitlines():
        if ")" in line and ";;" in line:
            patterns, _, verdict = line.partition(")")
            arms[verdict.strip()] = patterns.strip()
    server_arm = next((pats for verdict, pats in arms.items() if "server=1" in verdict), "")

    for pattern in R7_PATTERNS:
        assert pattern in server_arm, f"{pattern} is not in the server arm: {arms}"


@pytest.mark.parametrize("pattern", R7_PATTERNS)
def test_the_registry_checks_job_glob_admits_the_same_two_patterns(lefthook_text, pattern):
    """Not in the spec, and the weakness its R7 leaves open: lefthook decides
    whether `registry-checks.sh` RUNS AT ALL from the job's `glob`, which lists
    only `AGENTS.md`, `server/loregarden/**`, `server/tests/**` and
    `client/src/**`. Routing the two patterns inside a script that is never
    invoked on a `lefthook.yml`-only commit is the same "examined nothing,
    exited 0" failure R7 exists to stop, one level up."""
    job = lefthook_text.split("name: registry-checks", 1)[1].split("- name:", 1)[0]

    assert pattern in job, f"the registry-checks job glob does not admit {pattern}"


def test_this_file_is_the_registry_test_the_routing_exists_for(registry_checks_text):
    """Closes the loop R7 opens: the two patterns route to the pytest arm, and
    the pytest arm selects files by the `registry` marker, which this module
    must carry. Without this assertion the two halves can both pass while
    nothing in the selected set grades `lefthook.yml`."""
    assert "pytest\\.mark\\.registry" in registry_checks_text


def test_module_is_marked_for_registry_checks(request: pytest.FixtureRequest):
    """R1/R7: this drift check belongs in pre-commit's registry checks — a
    catalog/gate drift should fail at the commit that introduces it, not two
    stages later. `registry-checks.sh` selects a module by the marker it
    carries, so the marker is the opt-in and this asserts it is still there."""
    assert request.node.get_closest_marker("registry") is not None, (
        "Opt this module back into the `registry` marker with a module-level "
        "`pytestmark`; without it the drift check runs only in the full suite."
    )
