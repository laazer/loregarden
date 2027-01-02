"""The slow mark on the merge-queue modules is keyed on the real-git fixture closure.

A module-level ``pytestmark = pytest.mark.slow(...)`` is keyed on the *file*, not on
what makes a test expensive, so it also exempts the cheap tests in that file and every
test added to it later, whatever that test does (lg-carry-product-3587). The rule this
module pins instead:

    a test is slow by construction **iff** its fixture closure reaches the ``origin``
    fixture — the real bare-repository + clone pair from ``tests.repo_templates``.

Membership keyed on that structural fact does not drift; membership keyed on a measured
time does, which is why the module-level mark was reached for in the first place
(lg-carry-product-3563).

The closure is *derived* from the fixture functions' own signatures, never from a
hand-written list of fixture names: a list is a second place the rule lives, and a
fixture layered on ``repo`` or ``entry`` would silently leave it. The fixtures are read
from both modules at once — ``test_merge_queue_failures`` defines only ``testing``
locally and imports ``origin``/``repo``/``workspace``/``github``/``entry`` from
``test_merge_queue_loop``, so a closure computed from one module's own namespace reads
all 34 of that module's tests as cheap and every check here passes vacuously.

Introspection only: this module imports the two test modules and reads their namespaces.
It runs no git, requests no fixture from the closure, and spawns no subprocess.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping

import pytest
from _pytest.fixtures import FixtureFunctionDefinition
from tests import conftest, test_merge_queue_failures, test_merge_queue_loop

#: The two modules whose marks this file governs. Their fixtures are read as one
#: namespace, which is the whole point: see the module docstring's TRAP.
MODULES = (test_merge_queue_loop, test_merge_queue_failures)

#: The single root of the expensive closure: everything that reaches it is expensive.
ROOT = "origin"

#: The exemption marker both the CI ceiling and the stage budget key on
#: (``tests/slow_test_ceiling.py``).
SLOW = "slow"


def _fixture_signatures(modules: Iterable[object]) -> dict[str, tuple[str, ...]]:
    """Fixture name -> the names it requests, over every module's visible namespace.

    A fixture imported into a module (``from tests.test_merge_queue_loop import
    origin_fixture``) is in that module's namespace and is registered under the name
    ``@pytest.fixture(name=...)`` gave it, not under the function's own name — which is
    why the key is ``FixtureFunctionDefinition.name``.

    ``tests.conftest`` is read first and the modules overlay it, matching pytest's own
    precedence: a conftest fixture layered on one of these (none is, at this commit) is
    then in the closure by itself rather than invisible to it.
    """
    signatures: dict[str, tuple[str, ...]] = {}
    for module in (conftest, *modules):
        for value in vars(module).values():
            if not isinstance(value, FixtureFunctionDefinition):
                continue
            # `pytest.fixture` wraps the function, so `signature` follows `__wrapped__`
            # to the parameters the fixture actually requests.
            signatures[value.name] = tuple(inspect.signature(value).parameters)
    return signatures


def expensive_closure(signatures: Mapping[str, tuple[str, ...]], root: str = ROOT) -> set[str]:
    """Every fixture that reaches ``root``, ``root`` included.

    A fixpoint rather than a walk of fixed depth: ``testing`` reaches ``origin`` only
    through ``entry`` -> ``workspace`` -> ``repo``, so a shallow pass misses it.

    An absent root is raised, never returned as an empty closure: pytest's fixture
    objects are an internal shape (``FixtureFunctionDefinition`` since pytest 9, an
    attribute on the function before it), and a detection that stops recognising them
    would otherwise report every test in both modules as cheap — a green file that
    checks nothing.
    """
    if root not in signatures:
        raise RuntimeError(
            f"no fixture named {root!r} was found in the modules' namespaces, so the "
            "real-git closure cannot be computed; pytest's fixture object shape likely "
            "changed and _fixture_signatures no longer recognises it"
        )
    reaching = {root}
    while True:
        grown = {
            name
            for name, requested in signatures.items()
            if name not in reaching and reaching.intersection(requested)
        }
        if not grown:
            return reaching
        reaching |= grown


def _parametrized_names(function: Callable[..., object]) -> set[str]:
    """The argument names ``@pytest.mark.parametrize`` supplies to ``function``.

    A parametrize argument shadows any fixture of the same name, so a test parametrized
    on ``repo`` requests no repository at all and must not be read as one that does.
    """
    names: set[str] = set()
    for mark in getattr(function, "pytestmark", []):
        if mark.name != "parametrize" or not mark.args:
            continue
        argnames = mark.args[0]
        spelled = argnames.split(",") if isinstance(argnames, str) else argnames
        names.update(str(name).strip() for name in spelled)
    return names


def requested_fixtures(function: Callable[..., object]) -> set[str]:
    """The fixture names ``function`` asks for, parametrize arguments excluded."""
    return set(inspect.signature(function).parameters) - _parametrized_names(function)


def slow_marks(function: Callable[..., object]) -> list[pytest.Mark]:
    """The ``slow`` marks on ``function``, read the way the ceiling reads them.

    Read as *marks*, not as the name of the decorator: an alias spelled
    ``pytest.mark.skipif`` or ``pytest.mark.xfail`` would be a decorator called
    ``GIT_CYCLE`` that exempts nothing, and a check keyed on the alias's name would
    call it marked.

    Function-level only, on purpose: a module-level ``pytestmark`` is what this ticket
    removes, so a mark that reaches a test only through the file is not a mark on the
    test. ``test_neither_module_defines_a_module_level_pytestmark`` refuses that
    spelling outright rather than counting it here.
    """
    return [mark for mark in getattr(function, "pytestmark", []) if mark.name == SLOW]


def _test_functions(module: object) -> dict[str, Callable[..., object]]:
    """``<module>::<name>`` -> the test function, for tests defined in ``module``.

    Keyed on ``__module__`` so a test function imported from elsewhere is not counted
    against the module that merely names it.
    """
    return {
        f"{module.__name__}::{name}": value
        for name, value in vars(module).items()
        if name.startswith("test_")
        and callable(value)
        and getattr(value, "__module__", "") == module.__name__
    }


def classify(modules: Iterable[object] = MODULES) -> dict[str, tuple[bool, bool]]:
    """``<module>::<test>`` -> (reaches the real-git closure, carries a slow mark)."""
    modules = tuple(modules)
    closure = expensive_closure(_fixture_signatures(modules))
    classified: dict[str, tuple[bool, bool]] = {}
    for module in modules:
        for label, function in _test_functions(module).items():
            reaches = bool(closure.intersection(requested_fixtures(function)))
            classified[label] = (reaches, bool(slow_marks(function)))
    return classified


def disagreements(
    classified: Mapping[str, tuple[bool, bool]],
) -> tuple[list[str], list[str]]:
    """(git-driving tests carrying no slow mark, cheap tests carrying one).

    Both directions, because the rule is an iff: a test that loses its fixtures and
    keeps the mark is the same drift as one that gains them without it.
    """
    unmarked = sorted(
        label for label, (reaches, marked) in classified.items() if reaches and not marked
    )
    spurious = sorted(
        label for label, (reaches, marked) in classified.items() if marked and not reaches
    )
    return unmarked, spurious


# --- The criteria ---------------------------------------------------------------


def test_neither_module_defines_a_module_level_pytestmark():
    """AC1. A file-keyed mark is the defect; it cannot come back under any spelling.

    ``hasattr`` rather than a source scan: a ``pytestmark`` imported from another module,
    or built in a loop, is the same file-keyed exemption and an AST scan for the
    assignment would not see it.
    """
    offenders = [module.__name__ for module in MODULES if hasattr(module, "pytestmark")]

    assert not offenders, (
        "these modules still carry a module-level slow mark, which exempts every test in "
        f"them including the cheap ones: {', '.join(offenders)}. Delete the `pytestmark` "
        "and put @GIT_CYCLE on the tests that reach the `origin` fixture."
    )


def test_the_slow_mark_sits_exactly_on_the_tests_that_reach_real_git():
    """AC1 + AC3. The iff, in both directions, naming the offenders."""
    unmarked, spurious = disagreements(classify())

    assert not unmarked and not spurious, (
        "the slow mark and the real-git fixture closure disagree.\n"
        "Reach `origin` but carry no slow mark (add @GIT_CYCLE):\n  "
        + ("\n  ".join(unmarked) or "(none)")
        + "\nCarry a slow mark but reach no expensive fixture (drop @GIT_CYCLE; CI's 5s "
        "ceiling should hold them):\n  " + ("\n  ".join(spurious) or "(none)")
    )


def test_every_slow_mark_in_both_modules_is_spelled_the_way_the_ceiling_accepts():
    """The mark must survive ``slow_test_ceiling.marker_error``, which takes
    ``reason=`` and nothing else. A GIT_CYCLE alias spelled with a positional reason, or
    with a second kwarg, fails every test in both modules at collection instead of
    exempting them — green here and red for everyone on the next run."""
    wrong = {}
    for module in MODULES:
        for label, function in _test_functions(module).items():
            for mark in slow_marks(function):
                reason = mark.kwargs.get("reason")
                blank = not isinstance(reason, str) or not reason.strip()
                if mark.args or set(mark.kwargs) - {"reason"} or blank:
                    wrong[label] = repr(mark)

    assert not wrong, (
        "`@pytest.mark.slow` takes only a non-empty reason=...; these do not: "
        f"{wrong}. See tests/slow_test_ceiling.py marker_error."
    )


# --- The checks that keep the checks above from passing vacuously ----------------


def test_the_closure_is_computed_over_both_modules_not_one():
    """The trap in one assertion: `testing` is defined in test_merge_queue_failures and
    reaches `origin` only through fixtures imported from test_merge_queue_loop. A closure
    computed over either module alone cannot contain it, and then all 34 of
    test_merge_queue_failures' tests read as cheap."""
    closure = expensive_closure(_fixture_signatures(MODULES))

    assert {"origin", "repo", "workspace", "github", "entry", "testing"} <= closure, (
        "the real-git closure is missing members, so tests that drive git read as cheap: "
        f"got {sorted(closure)}"
    )


def test_both_modules_contribute_git_driving_and_cheap_tests():
    """A closure that collapsed to {origin}, or one computed per module, would report a
    module as all-cheap and leave the iff check trivially satisfiable by deleting every
    mark. Counts are not pinned — a test added later must not fail this file — but each
    module must still be seen to hold tests of both kinds."""
    classified = classify()

    for module in MODULES:
        kinds = {
            reaches
            for label, (reaches, _) in classified.items()
            if label.startswith(f"{module.__name__}::")
        }
        assert kinds == {True, False}, (
            f"{module.__name__} classifies as all-"
            f"{'git-driving' if kinds == {True} else 'cheap'}; the closure is wrong, not the module"
        )


def test_the_cheap_near_misses_are_not_read_as_git_driving():
    """Two things recorded in these modules that must NOT match. `session` sounds
    expensive and is not in the closure (it takes only `isolated_db`), and a test can
    name a repository in its own name while requesting none."""
    signatures = _fixture_signatures(MODULES)
    closure = expensive_closure(signatures)

    assert not closure.intersection({"session", "isolated_db", "tmp_path", "monkeypatch"})
    near_miss = (
        test_merge_queue_loop.test_only_githubs_plan_refusal_reads_as_a_repo_without_required_checks
    )
    assert not closure.intersection(requested_fixtures(near_miss)), (
        "a test that merely names a repo must not be read as one that builds one: "
        f"it requests {sorted(requested_fixtures(near_miss))}"
    )


def test_a_fixture_layered_on_a_closure_member_joins_the_closure_by_itself():
    """AC3's 'derived, never a hand-written name list'. A list would classify a new
    fixture built on `entry` as cheap; the fixpoint must not."""
    signatures = {
        ROOT: ("tmp_path",),
        "repo": (ROOT,),
        "entry": ("session", "repo"),
        "session": ("isolated_db",),
        "a_new_fixture_nobody_has_written_yet": ("entry", "monkeypatch"),
        "unrelated": ("tmp_path", "monkeypatch"),
    }

    closure = expensive_closure(signatures)

    assert closure == {ROOT, "repo", "entry", "a_new_fixture_nobody_has_written_yet"}


def test_an_unrecognised_fixture_shape_raises_instead_of_reporting_everything_cheap():
    """The one way this whole file could pass while checking nothing: pytest changes the
    object `@pytest.fixture` returns, `_fixture_signatures` recognises none of them, and
    an empty closure reports all 68 tests as cheap. That must be an error, not a pass."""
    with pytest.raises(RuntimeError, match="no fixture named 'origin'"):
        expensive_closure({"repo": ("origin",), "session": ("isolated_db",)})


def test_a_parametrize_argument_shadowing_a_fixture_name_is_not_a_fixture():
    """A test parametrized on `repo` requests no repository; reading the raw signature
    would mark it and then the iff check would demand a mark for a 0.00s test."""

    @pytest.mark.parametrize("repo, flag", [("a", True)])
    def parametrized(repo, flag, tmp_path):
        pass

    assert requested_fixtures(parametrized) == {"tmp_path"}


def test_an_alias_that_is_not_a_slow_mark_does_not_count_as_one():
    """Keyed on the mark, not on the decorator's name: a `GIT_CYCLE` bound to any other
    marker exempts nothing, and must read as unmarked."""
    not_slow = pytest.mark.skipif(False, reason="not the slow marker")
    really_slow = pytest.mark.slow(reason="it drives merge-queue cycles over real git")

    @not_slow
    def wrongly_aliased():
        pass

    @really_slow
    def correctly_aliased():
        pass

    assert slow_marks(wrongly_aliased) == []
    assert [mark.kwargs for mark in slow_marks(correctly_aliased)] == [
        {"reason": "it drives merge-queue cycles over real git"}
    ]


def test_the_conformance_check_names_offenders_in_both_directions():
    """The iff check's message is its whole value: a one-armed comparison still passes
    over correct code, so the reporting is exercised against both kinds of drift."""
    unmarked, spurious = disagreements(
        {
            "m::drives_git_unmarked": (True, False),
            "m::cheap_but_marked": (False, True),
            "m::drives_git_marked": (True, True),
            "m::cheap_and_bare": (False, False),
        }
    )

    assert unmarked == ["m::drives_git_unmarked"]
    assert spurious == ["m::cheap_but_marked"]


def test_a_test_imported_from_another_module_is_not_counted_against_this_one():
    """The sibling modules import these fixtures by name; were a test function ever
    imported the same way, it would be graded twice and named under the wrong file."""
    labels = set(_test_functions(test_merge_queue_failures))

    assert labels
    assert all(label.startswith("tests.test_merge_queue_failures::") for label in labels)
    assert (
        "tests.test_merge_queue_failures::test_a_staged_commit_whose_checks_pass_lands_its_own_tree"
        not in labels
    )
