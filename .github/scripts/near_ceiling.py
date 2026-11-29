"""Server tests creeping toward the per-test ceiling, named while there is still room.

`server/tests/slow_test_ceiling.py` fails a test over 5 s in CI, and only in CI:
on a developer machine it reports and fails nothing, since wall clock there is
noise. So a test that grows a little with every change, like one that scans the
whole test tree, is first seen when a pull request's run tips it over, on
whichever pull request that happens to be, in the merge queue.

One CI run cannot say a test is near the ceiling either: in one run the slowest
1% of tests ran 2.6-5.8x their usual time (first-touch work landing on whichever
test meets it). Main's baseline runs can. `medians` takes each server test's
median call seconds over the runs the baseline was built from (ten of
them), and the baseline keeps those at `NEAR` of the ceiling or more. `check`
warns on each, as an annotation on every pull request and a section of its
summary, until it is made faster or marked.

Only the call is read. The profile records pytest's whole setup phase, where
the ceiling counts only the test's function-scoped fixtures, and on main's runs
that difference was most of what setup held: `test_prod_shape`'s session
template test read 0.01-11s of setup around a 0.01s call, as whichever test
first met the module's scenario. Read with setup, it and one other were named
falsely out of four. A test whose own fixtures are what is slow is therefore
not named here; the ceiling still fails it. Read by call alone, main's ten
newest runs on 2026-11-29 named two: the branch-rule census at 4.92s and
`test_every_lane_hold_re_arms_its_stage` at 4.44s, whose slowest run was 5.17s.

A test the ceiling exempts (listed in `slow_test_ratchet.py`, or marked
`@pytest.mark.slow`) is not named: it cannot fail, so there is nothing to warn of.
The exemptions are read from the checkout being checked, so a pull request that
marks a test sees its warning go.
"""

from __future__ import annotations

import ast
import importlib.util
import statistics
from pathlib import Path
from typing import Any

#: The fraction of the ceiling at which a test is named.
NEAR = 0.7
SERVER = "server"
CALL_METRIC = "call_seconds"


def _module(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ceiling_seconds(tests_dir: Path) -> float:
    """The per-test ceiling the server suite enforces."""
    return float(_module(tests_dir / "slow_test_ceiling.py").CEILING_SECONDS)


def _marked_slow(decorator: ast.expr) -> bool:
    target = decorator.func if type(decorator) is ast.Call else decorator
    return ast.unparse(target).endswith("mark.slow")


def exempt(tests_dir: Path) -> tuple[frozenset[str], frozenset[str]]:
    """The ratchet's node ids, and the `file::name` of every test marked slow."""
    inherited = frozenset(_module(tests_dir / "slow_test_ratchet.py").INHERITED)
    marked = set()
    root = tests_dir.parent
    for path in sorted(tests_dir.rglob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        # Parsing every test module took 2s, and grows with the suite; few say this.
        if "mark.slow" not in source:
            continue
        tree = ast.parse(source)
        rel = path.relative_to(root).as_posix()
        stack: list[tuple[str, ast.AST]] = [("", tree)]
        while stack:
            prefix, node = stack.pop()
            for child in ast.iter_child_nodes(node):
                if type(child) is ast.ClassDef:
                    stack.append((f"{prefix}{child.name}::", child))
                elif type(child) in (ast.FunctionDef, ast.AsyncFunctionDef) and any(
                    _marked_slow(d) for d in child.decorator_list
                ):
                    marked.add(f"{rel}::{prefix}{child.name}")
    return inherited, frozenset(marked)


def medians(runs: list[list[dict]]) -> dict[str, float]:
    """Each server test's median call seconds over `runs` (one profile list per run)."""
    seen: dict[str, list[float]] = {}
    for profiles in runs:
        for profile in profiles:
            if profile.get("suite") != SERVER:
                continue
            for test in profile["tests"]:
                call = test["metrics"].get(CALL_METRIC)
                if call is None:  # setup failed or skipped it: there was no call to time
                    continue
                seen.setdefault(test["nodeid"], []).append(float(call))
    return {nodeid: statistics.median(times) for nodeid, times in seen.items()}


def near(times: dict[str, float], ceiling: float) -> list[dict[str, Any]]:
    """The tests at `NEAR` of `ceiling` or more, slowest first."""
    floor = NEAR * ceiling
    return [
        {"nodeid": nodeid, "seconds": round(seconds, 2)}
        for nodeid, seconds in sorted(times.items(), key=lambda kv: (-kv[1], kv[0]))
        if seconds >= floor
    ]


def unexempt(found: list[dict[str, Any]], tests_dir: Path) -> list[dict[str, Any]]:
    """`found` without the tests the ceiling exempts in this checkout."""
    inherited, marked = exempt(tests_dir)
    return [
        entry
        for entry in found
        if entry["nodeid"] not in inherited and entry["nodeid"].split("[", 1)[0] not in marked
    ]


def report(found: list[dict[str, Any]], ceiling: float) -> tuple[list[str], str]:
    """The annotations to print and the summary section, for tests near the ceiling."""
    if not found:
        return [], ""
    floor = NEAR * ceiling
    annotations = [
        f"::warning title=Near the per-test ceiling::{entry['nodeid']} takes "
        f"{entry['seconds']:.2f}s on main (median), {entry['seconds'] / ceiling:.0%} of the "
        f"{ceiling:g}s ceiling CI fails it at"
        for entry in found
    ]
    lines = [
        "### Near the per-test ceiling",
        "",
        f"Tests whose median call time over main's baseline runs is {floor:.1f}s or more "
        f"({NEAR:.0%} of the {ceiling:g}s ceiling). CI fails one that goes over; make it "
        'faster, or mark it `@pytest.mark.slow(reason="...")` with why it cannot be.',
        "",
        *(f"- `{entry['nodeid']}`: {entry['seconds']:.2f}s" for entry in found),
        "",
    ]
    return annotations, "\n".join(lines)
