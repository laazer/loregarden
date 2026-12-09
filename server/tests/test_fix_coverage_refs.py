"""One shared Prevention-shape parser, read by both the record and the PR check.

`loregarden_record_fix_coverage` refused a well-formed jest Prevention that
`.github/scripts/pr_fix_coverage_check.py` already accepted, because each side
carried its own copy of the accepted shape and only one of them grew a jest
branch. These tests pin the extraction (lg-carry-product-1384 AC1-AC4, AC10,
AC11):

- the shared module is `.github/scripts/fix_coverage_refs.py`, parsable under
  Python 3.9, importable with the standard library alone, and touching no
  filesystem;
- both sides use *the same objects*, not equal copies, so a later copy-paste
  reds a test rather than drifting for the life of a feature;
- `services/fix_coverage.py` finds the checkout by walking up for a repository
  marker, and raises naming the path it looked for when the module is absent.

What is deliberately *not* shared is existence: at spec time the prevention
test is planned, not written (`services/fix_coverage.py` docstring), so the
record checks shape only and the PR check proves existence later. See
`test_fix_coverage.py` for that asymmetry and why it is not a conformance case.

Contract the implementation must expose — nothing at HEAD does yet, so every
test here fails on a missing name until it is built:

- `.github/scripts/fix_coverage_refs.py`, exposing (under any names) the three
  compiled patterns — python ref, quoted jest ref, unquoted jest ref — and the
  one refusal string naming both accepted spellings;
- `loregarden.services.fix_coverage.find_checkout_root(start: Path) -> Path`;
- `loregarden.services.fix_coverage.load_refs(start: Path) -> ModuleType`,
  raising `RuntimeError` naming the file it looked for.

The patterns are resolved here by what they match, not by their names, so the
implementation is free to name them: what is pinned is that there is exactly
one of each role and that both consumers hold that very object.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from loregarden.mcp.fix_coverage_tools import FIX_COVERAGE_TOOL_DEFINITIONS
from loregarden.services import fix_coverage as service
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_fix_coverage import ANSWERS

_ROOT = OWN_CHECKOUT_ROOT
_SCRIPTS = _ROOT / ".github" / "scripts"
REFS = _SCRIPTS / "fix_coverage_refs.py"
#: The name both consumers must import it under, so the process holds one instance.
CANONICAL_NAME = "fix_coverage_refs"
CHECK = _SCRIPTS / "pr_fix_coverage_check.py"
SERVICE = _ROOT / "server" / "loregarden" / "services" / "fix_coverage.py"

#: Probes that separate the three accepted shapes from each other.
PY_REF = "server/tests/test_x.py::test_name"
JEST_REF = 'client/src/lib/__tests__/u.test.ts::"a jest name"'
JEST_UNQUOTED_REF = "client/src/lib/__tests__/u.test.ts::aJestName"

#: Both accepted spellings, as every refusal about Prevention must name them.
PYTHON_SPELLING = ".py::"
JEST_SPELLING = ".test.ts::"

#: Modules that would make the shared parser a filesystem reader rather than a
#: shape; the PR check owns existence, and the record must not import its way
#: into doing the same (AC1, AC6).
FILESYSTEM_MODULES = {
    "os",
    "pathlib",
    "io",
    "shutil",
    "glob",
    "tempfile",
    "subprocess",
    "fileinput",
}
FILESYSTEM_CALLS = {"open", "read_text", "read_bytes", "is_file", "exists", "iterdir", "glob"}


def _load(path: Path, name: str) -> ModuleType:
    """A fresh copy of a file-path module, under a name nothing else holds."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"{path} is not loadable"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _role(pattern: re.Pattern) -> str | None:
    """Which accepted shape ``pattern`` recognises, by what it matches."""
    hits = (
        bool(pattern.search(PY_REF)),
        bool(pattern.search(JEST_REF)),
        bool(pattern.search(JEST_UNQUOTED_REF)),
    )
    return {
        (True, False, False): "python",
        (False, True, False): "jest",
        (False, False, True): "jest_unquoted",
    }.get(hits)


def _patterns_by_role(module: ModuleType) -> dict[str, re.Pattern]:
    """The module's compiled ref patterns, keyed by the shape each recognises.

    A role claimed twice is a failure, not a last-one-wins: two patterns for
    one shape is the duplication this ticket removes.
    """
    found: dict[str, re.Pattern] = {}
    for value in vars(module).values():
        if value.__class__ is not re.Pattern:
            continue
        role = _role(value)
        if role is None:
            continue
        assert role not in found, (
            f"{module.__name__} has two patterns for the {role} ref shape: "
            f"{found[role].pattern!r} and {value.pattern!r}"
        )
        found[role] = value
    return found


def _refusals(module: ModuleType) -> list[str]:
    """The module's strings naming both accepted spellings.

    Dunders are skipped: `__doc__` is a module attribute too, and a docstring that
    documents both spellings is documentation, not a second copy of the refusal.
    """
    return [
        value
        for name, value in vars(module).items()
        if not name.startswith("__")
        and value.__class__ is str
        and PYTHON_SPELLING in value
        and JEST_SPELLING in value
    ]


def _string_literals(source: str) -> list[str]:
    """Every string literal a module uses, docstrings excluded.

    A docstring documenting both accepted spellings is documentation, not a second
    copy of the refusal: the check's own module docstring says what the section asks
    for, and must keep saying it.
    """
    tree = ast.parse(source)
    documented = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if node.__class__ in (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        and node.body
        and node.body[0].__class__ is ast.Expr
        and node.body[0].value.__class__ is ast.Constant
        and node.body[0].value.value.__class__ is str
    }
    return [
        node.value
        for node in ast.walk(tree)
        if node.__class__ is ast.Constant
        and node.value.__class__ is str
        and id(node) not in documented
    ]


def _compiled_literals(source: str) -> list[str]:
    """Every string literal a module passes to `re.compile(...)`, inlined or not."""
    literals = []
    for node in ast.walk(ast.parse(source)):
        if node.__class__ is not ast.Call:
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name != "compile" or not node.args:
            continue
        for part in ast.walk(node.args[0]):
            if part.__class__ is ast.Constant and part.value.__class__ is str:
                literals.append(part.value)
    return literals


@pytest.fixture(name="refs")
def refs_fixture() -> ModuleType:
    """The one instance of the shared module this process holds.

    Identity is the whole point of AC2/AC3, so this fixture must not hand back a
    private copy: it registers the module under its canonical name, the way a
    consumer importing it does, and every consumer must reach that same object.
    A second instance in the process is a drift path of its own, so a cached
    module loaded from somewhere else fails here rather than being used.
    """
    assert REFS.is_file(), f"the shared shape parser is missing: {REFS}"
    cached = sys.modules.get(CANONICAL_NAME)
    if cached is None:
        sys.modules.setdefault(CANONICAL_NAME, _load(REFS, CANONICAL_NAME))
        cached = sys.modules[CANONICAL_NAME]
    assert cached.__file__ == str(REFS), (
        f"{CANONICAL_NAME} in this process was loaded from {cached.__file__}, not {REFS}"
    )
    return cached


@pytest.fixture(name="check")
def check_fixture() -> ModuleType:
    return _load(CHECK, "pr_fix_coverage_check_under_test")


# ---- AC1: one shared shape parser, stdlib-only and filesystem-free ----------


def test_the_shared_module_exposes_one_pattern_per_accepted_shape(refs):
    """AC1: the three accepted Prevention shapes, each recognised by exactly one pattern."""
    assert set(_patterns_by_role(refs)) == {"python", "jest", "jest_unquoted"}


def test_the_shared_module_exposes_one_refusal_naming_both_spellings(refs):
    """AC1/AC10: the single refusal text, so three callers cannot word it three ways."""
    assert len(_refusals(refs)) == 1, (
        "expected exactly one refusal string naming both `.py::` and `.test.ts::`; "
        f"found {len(_refusals(refs))}"
    )


def test_the_shared_module_parses_under_python_39():
    """AC1: `.github/scripts/` is graded at py39 (`.lefthook/scripts/py-staged-paths.sh`),
    and the CI check imports its sibling under the system python3."""
    ast.parse(REFS.read_text(encoding="utf-8"), filename=str(REFS), feature_version=(3, 9))


def test_the_shared_module_declares_no_non_stdlib_import():
    """AC1: no `loregarden` import and no third-party import, or the CI script cannot load it."""
    tree = ast.parse(REFS.read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if node.__class__ is ast.Import:
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif node.__class__ is ast.ImportFrom and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    outside = sorted(root for root in roots if root not in sys.stdlib_module_names)
    assert outside == [], f"{REFS.name} imports outside the standard library: {outside}"


def test_the_shared_module_touches_no_filesystem():
    """AC1: it is a shape, not a reader. Existence stays the PR check's job (AC6)."""
    source = REFS.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if node.__class__ is ast.Import:
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif node.__class__ is ast.ImportFrom and node.module:
            imported.add(node.module.split(".")[0])
    assert imported & FILESYSTEM_MODULES == set(), (
        f"{REFS.name} imports a filesystem module: {sorted(imported & FILESYSTEM_MODULES)}"
    )
    called = {
        getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        for node in ast.walk(tree)
        if node.__class__ is ast.Call
    }
    assert called & FILESYSTEM_CALLS == set(), (
        f"{REFS.name} reads the filesystem: {sorted(called & FILESYSTEM_CALLS)}"
    )


def test_the_shared_module_imports_in_isolation(tmp_path):
    """AC1: imported with only its own directory importable — no loregarden install,
    no server package, no site-packages of this repo's venv on the path."""
    program = (
        "import re\n"
        "import fix_coverage_refs as m\n"
        "names = [k for k, v in vars(m).items() if v.__class__ is re.Pattern]\n"
        "assert names, 'no compiled patterns exposed'\n"
        "try:\n"
        "    import loregarden\n"
        "except ImportError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('loregarden was importable; this proves nothing')\n"
        "print('ok')\n"
    )
    script = tmp_path / "probe.py"
    script.write_text(program, encoding="utf-8")
    done = subprocess.run(
        # -S: no site-packages, so this repo's venv (pydantic, sqlmodel) is unreachable
        # and only the standard library plus `.github/scripts/` is importable.
        [sys.executable, "-S", str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={
            "PYTHONPATH": str(_SCRIPTS),
            "PYTHONNOUSERSITE": "1",
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
        },
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    assert done.stdout.strip() == "ok"


#: Every file spelling jest's `testMatch` collects, which the shared shape must take.
JEST_FILE_SPELLINGS = (
    "client/src/lib/__tests__/u.test.ts",
    "client/src/lib/__tests__/u.test.tsx",
    "client/src/lib/__tests__/u.spec.ts",
    "client/src/lib/__tests__/u.spec.tsx",
)
#: Values the python shape must not take: a client ref, a non-test function, no `::`.
NOT_A_PYTEST_REF = (
    'client/src/lib/__tests__/u.test.ts::"a name"',
    "server/tests/test_u.py::helper",
    "server/tests/test_u.py",
    "server/tests/notes.txt::test_u",
)


def test_the_shared_jest_shape_covers_every_jest_file_spelling(refs):
    """Break pass: a jest pattern narrowed to `.test.ts` satisfies every identity and
    role assertion here while silently refusing `.spec.tsx`, which jest does collect —
    which is this ticket's own defect in miniature."""
    jest = _patterns_by_role(refs)["jest"]
    for path in JEST_FILE_SPELLINGS:
        assert jest.search(f'{path}::"a name"'), path


def test_the_shared_python_shape_takes_only_a_pytest_function(refs):
    """Break pass: a python pattern loosened to any `path::name` would make the record
    accept a client reference through the *python* branch, so the jest rules the PR
    check applies (placement, skipped, runtime-named) would never be reached."""
    python = _patterns_by_role(refs)["python"]
    for value in NOT_A_PYTEST_REF:
        assert python.search(value) is None, value


# ---- AC2 / AC3: both sides use the same objects ----------------------------


def test_the_pr_check_uses_the_shared_patterns_themselves(refs, check):
    """AC2: identity, not equality — a copy-paste makes new objects and reds this."""
    shared = _patterns_by_role(refs)
    used = _patterns_by_role(check)
    assert set(used) == set(shared), f"the check recognises {sorted(used)}, shared {sorted(shared)}"
    for role, pattern in used.items():
        assert pattern is shared[role], (
            f"the check's {role} ref pattern is a copy of the shared one, not the shared one"
        )


def test_the_pr_check_uses_the_shared_refusal_itself(refs, check):
    """AC2/AC10: one wording, held in one place."""
    assert _refusals(check) == _refusals(refs)


def test_the_pr_check_defines_no_ref_shape_of_its_own():
    """AC2: a re-inlined ref pattern must spell `::`, and a re-inlined refusal must
    name both spellings — neither may appear in the check's own source again."""
    source = CHECK.read_text(encoding="utf-8")
    inlined = [literal for literal in _compiled_literals(source) if "::" in literal]
    assert inlined == [], f"{CHECK.name} compiles a ref pattern of its own: {inlined}"
    reworded = [
        literal
        for literal in _string_literals(source)
        if PYTHON_SPELLING in literal and JEST_SPELLING in literal
    ]
    assert reworded == [], f"{CHECK.name} spells the refusal itself: {reworded}"


def test_the_record_uses_the_same_objects_as_the_pr_check(check):
    """AC3: `services/fix_coverage.py` loads the shared module and uses its objects,
    so the record and the check cannot disagree about shape."""
    shared = _patterns_by_role(check)
    used = _patterns_by_role(service.load_refs(SERVICE))
    assert set(used) == set(shared)
    for role, pattern in used.items():
        assert pattern is shared[role], (
            f"the record's {role} ref pattern is not the object the PR check uses; "
            "both sides must reach one module instance (register it in sys.modules)"
        )


def test_the_record_defines_no_ref_shape_of_its_own():
    """AC3: `_TEST_REF` is gone, and nothing replaced it in place."""
    source = SERVICE.read_text(encoding="utf-8")
    assert re.search(r"(?<![\w.])_TEST_REF\b", source) is None, (
        "_TEST_REF must be gone, not kept beside the shared module"
    )
    inlined = [literal for literal in _compiled_literals(source) if "::" in literal]
    assert inlined == [], f"fix_coverage.py compiles a ref pattern of its own: {inlined}"


# ---- AC4: the loader walks for a marker, and fails loudly ------------------


def test_the_checkout_is_found_by_marker_walk_not_by_depth():
    """AC4: mutmut runs the suite from a copy at `server/mutants/`, where a depth-based
    root names `server/` — which holds `pyproject.toml`, so the marker cannot be that."""
    nested = _ROOT / "server" / "mutants" / "tests" / "one" / "deeper" / "fix_coverage.py"
    assert service.find_checkout_root(nested) == _ROOT


def test_the_checkout_is_found_from_the_service_itself():
    """AC4: the ordinary case, from where the module actually lives."""
    assert service.find_checkout_root(SERVICE) == _ROOT


def test_a_checkout_without_the_shared_module_raises_naming_the_path(tmp_path):
    """AC4: no fallback to a python-only pattern and no silent accept-everything —
    the loader raises, and names the file it looked for so the reader can fix it."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "lefthook.yml").write_text("", encoding="utf-8")
    start = tmp_path / "server" / "loregarden" / "services" / "fix_coverage.py"

    with pytest.raises(RuntimeError) as refused:
        service.load_refs(start)

    message = str(refused.value)
    assert REFS.name in message, message
    assert str(tmp_path) in message, f"the raise must name the path it looked for: {message}"


def test_a_checkout_whose_shared_module_cannot_be_loaded_raises(tmp_path):
    """AC4: an unloadable module is as loud as an absent one — never a quiet fallback."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "lefthook.yml").write_text("", encoding="utf-8")
    scripts = tmp_path / ".github" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / REFS.name).write_text("this is not python(\n", encoding="utf-8")

    with pytest.raises((RuntimeError, SyntaxError)) as refused:
        service.load_refs(tmp_path / "server" / "loregarden" / "services" / "fix_coverage.py")

    assert REFS.name in str(refused.value), str(refused.value)


def test_a_path_above_every_marker_raises_rather_than_reading_another_tree(tmp_path):
    """AC4: the walk running out is a failure, not a default."""
    with pytest.raises(RuntimeError):
        service.find_checkout_root(tmp_path / "nothing" / "here.py")


# ---- AC10 / AC11: what a person reads, before and after the refusal --------


def test_the_pr_checks_own_no_test_text_names_both_spellings(refs, check):
    """AC10: the refusal a reviewer meets in CI is the shared constant."""
    found = check._prevention_problems("a sentence naming no test at all", _ROOT)
    assert len(found) == 1, found
    assert PYTHON_SPELLING in found[0] and JEST_SPELLING in found[0], found
    assert _refusals(refs)[0] in found[0]


def test_the_records_refusal_is_the_shared_text_itself(refs):
    """AC10. Break pass: three refusals that each name both spellings in their own words
    drift again the moment one is edited. The wording is one constant, used verbatim."""
    with pytest.raises(ValueError) as refused:
        service.parse_fix_coverage({**ANSWERS, "prevention": "the new guard covers it"})

    assert _refusals(refs)[0] in str(refused.value), str(refused.value)


def test_the_record_tools_prevention_description_names_both_spellings():
    """AC11: the text an agent reads immediately *before* writing the value. A parser
    that accepts jest while the schema teaches only python leaves the defect reachable."""
    definition = next(
        d for d in FIX_COVERAGE_TOOL_DEFINITIONS if str(d["name"]).endswith("record_fix_coverage")
    )
    prevention = definition["inputSchema"]["properties"]["prevention"]["description"]
    assert PYTHON_SPELLING in prevention, prevention
    assert JEST_SPELLING in prevention, prevention
    description = definition["description"]
    assert PYTHON_SPELLING in description and JEST_SPELLING in description, description


# ---- AC14: the module is handed over by path, not through interpreter globals


#: Seeded under the canonical name *before* `loregarden.services.fix_coverage`
#: imports, so the service's own `load_refs` meets an entry it must both reject (it
#: was loaded from elsewhere) and replace (the check reads this name, not the
#: service's variable). A process that can seed this is not the threat model; the
#: single-instance mechanism AC2/AC3 built claiming to hold in every branch is.
_SEEDED_IDENTITY_PROBE = """
import importlib.util, json, sys, types

check_path, foreign_file = sys.argv[1], sys.argv[2]
foreign = types.ModuleType("fix_coverage_refs")
if foreign_file:
    foreign.__file__ = foreign_file
sys.modules["fix_coverage_refs"] = foreign

from loregarden.services import fix_coverage as service

spec = importlib.util.spec_from_file_location("check_under_seed", check_path)
check = importlib.util.module_from_spec(spec)
result = {"check_error": "", "shares_every_object": None}
try:
    spec.loader.exec_module(check)
except Exception as exc:
    result["check_error"] = type(exc).__name__ + ": " + str(exc)
else:
    held = service._REFS
    result["shares_every_object"] = (
        check.PY_TEST_REF is held.PY_TEST_REF
        and check.JEST_TEST_REF is held.JEST_TEST_REF
        and check.JEST_UNQUOTED_REF is held.JEST_UNQUOTED_REF
        and check.PREVENTION_SHAPE == held.PREVENTION_SHAPE
    )
registered = sys.modules["fix_coverage_refs"]
result["registered_is_the_one_held"] = registered is service._REFS
result["registered_file"] = getattr(registered, "__file__", "")
print(json.dumps(result))
"""


def _probe_under_a_foreign_registration(foreign_file: str) -> dict:
    """The child's report, run in its own interpreter.

    A subprocess rather than `monkeypatch`: the seed has to be in place *before* the
    service imports, and this process imported it long ago. Reloading it in place
    would rebind `FixCoverage` for every other test holding the class.
    """
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _SEEDED_IDENTITY_PROBE, str(CHECK), foreign_file],
        cwd=str(OWN_CHECKOUT_ROOT / "server"),
        env={**os.environ, "PYTHONPATH": str(OWN_CHECKOUT_ROOT / "server")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, f"the probe itself failed:\n{done.stderr}"
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "foreign_file",
    [
        pytest.param("/tmp/not-this-checkout/fix_coverage_refs.py", id="loaded-from-elsewhere"),
        pytest.param("", id="no-__file__-at-all"),
    ],
)
def test_a_foreign_registration_is_replaced_by_the_module_the_service_loaded(foreign_file):
    """AC14(a): `load_refs` registers what it loaded unconditionally.

    `sys.modules.setdefault` is a no-op in precisely the branch that has just
    rejected the cached entry, so the name the PR check imports keeps pointing at the
    foreign module while the service holds the real one. Break pass: the second
    parameter seeds a module with no `__file__` at all, which is the shape a rejection
    read as a bare `cached.__file__` would raise `AttributeError` on rather than
    reject.
    """
    report = _probe_under_a_foreign_registration(foreign_file)

    assert report["registered_is_the_one_held"], (
        "sys.modules['fix_coverage_refs'] is still the foreign module "
        f"({report['registered_file']!r}) after the service rejected it; register what "
        "was loaded unconditionally, never with setdefault"
    )
    assert report["check_error"] == "", report["check_error"]
    assert report["shares_every_object"], (
        "the PR check imported a different instance than the record holds"
    )


def test_load_refs_hands_back_the_registered_instance_rather_than_a_new_one():
    """AC14(a). Break pass: an unconditional registration that also skips the cache
    read would hand every caller a fresh instance, so the objects the check imported
    at its own load time would stop being the objects the record holds."""
    first = service.load_refs(SERVICE)

    assert service.load_refs(SERVICE) is first
    assert sys.modules[CANONICAL_NAME] is first


@pytest.fixture(name="scripts_dir_off_sys_path")
def scripts_dir_off_sys_path_fixture(monkeypatch):
    """`sys.path` without `.github/scripts`, and the sibling not already imported.

    Break pass: the check inserts its directory only when it is absent, so a test
    that merely compares `sys.path` across a load passes vacuously in any process
    where an earlier test already loaded the check and left the entry behind -- which
    is the leak being asserted gone. Evicting `fix_coverage_refs` as well makes the
    load genuinely reach for the sibling instead of finding it already registered.
    """
    monkeypatch.delitem(sys.modules, CANONICAL_NAME, raising=False)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if Path(str(p)) != _SCRIPTS])
    assert not any(Path(str(p)) == _SCRIPTS for p in sys.path)


def test_loading_the_check_leaves_sys_path_as_it_found_it(scripts_dir_off_sys_path):
    """AC14(b): a permanent `sys.path` entry makes every other module in
    `.github/scripts/` importable by bare name for the rest of the process."""
    before = list(sys.path)

    loaded = _load(CHECK, "pr_fix_coverage_check_sys_path_probe")

    assert set(_patterns_by_role(loaded)) == {"python", "jest", "jest_unquoted"}
    assert list(sys.path) == before, (
        "loading the PR check changed sys.path: "
        f"{[p for p in sys.path if p not in before]} added, "
        f"{[p for p in before if p not in sys.path]} removed"
    )


def test_loading_the_check_keeps_a_scripts_directory_sys_path_already_had(
    scripts_dir_off_sys_path,
):
    """AC14(b). Break pass: a `finally` that removes the directory unconditionally
    restores nothing -- it takes away an entry the process put there on purpose."""
    sys.path.insert(0, str(_SCRIPTS))
    before = list(sys.path)

    _load(CHECK, "pr_fix_coverage_check_kept_path_probe")

    assert list(sys.path) == before, f"sys.path is now {sys.path[:3]}, was {before[:3]}"


def test_the_check_reaches_the_sibling_through_sys_modules(scripts_dir_off_sys_path):
    """AC14(b). Break pass: the obvious way to stop touching `sys.path` is a second
    `spec_from_file_location` in the check, which builds an instance of its own and
    makes the identity AC2 and AC3 ask for unreachable.

    Measured, and the reason this asserts the *registration* rather than comparing
    patterns across two loads of the check: `re.compile` caches, so two separately
    loaded copies of the shared module often hand out the very same `Pattern` object
    and an identity assertion over patterns alone passes under exactly that wrong
    implementation. The cache is evictable, so whether it passes depends on how many
    regexes the session compiled in between -- it can only ever false-pass, but that
    is the direction that matters. One instance per process is what `sys.modules` is
    for, and its registration is the thing that cannot be faked by a cache hit.
    """
    loaded = _load(CHECK, "pr_fix_coverage_check_registration_probe")

    assert CANONICAL_NAME in sys.modules, (
        f"loading the check left no {CANONICAL_NAME} in sys.modules, so it reached the "
        "sibling by path and built an instance only it holds"
    )
    registered = sys.modules[CANONICAL_NAME]
    assert registered.__file__ == str(REFS), registered.__file__
    for role, pattern in _patterns_by_role(loaded).items():
        assert pattern is _patterns_by_role(registered)[role], (
            f"the check's {role} pattern is not the registered module's own object"
        )


# ---- the root these tests read is the branch's own, not whatever the process
# ---- was told about (lg-carry-product-1384 AC1-AC3, AC10, AC12, AC13) -------

#: Every test module asserting something about a file THIS BRANCH changed:
#: `fix_coverage_refs.py` is new here, and `pr_fix_coverage_check.py`'s
#: `PREVENTION_SHAPE` and sibling import and `pr_ux_section_precheck.py`'s split
#: guard are added here. Each must therefore read *this* tree.
#: `test_tree_fix_section.py` is not listed: the only file it reads through its
#: own root that this branch does not touch is `pr_ux_section_check.py`, and its
#: fix-coverage module is already bound to the own checkout.
MODULES_READING_THIS_TREE = (
    "tests.test_fix_coverage_refs",
    "tests.test_pr_ux_section_precheck",
    "tests.test_fix_coverage",
    "tests.test_pr_fix_coverage_check",
)

#: `pr_fix_coverage_check.py` as a checkout predating this branch holds it: no
#: `PREVENTION_SHAPE`, and no `fix_coverage_refs` beside it to import. Written
#: here rather than read from git history, because the commit before this branch
#: exists only in the branch's own history: the merge queue squashes the branch
#: onto main, and the staged commit CI checks out has no such ancestor.
_FIX_COVERAGE_CHECK_BEFORE_THIS_BRANCH = (
    '"""PR fix coverage check, as it stood before the shared Prevention-shape parser."""\n'
    "\n"
    "import sys\n"
    "\n"
    "\n"
    "def main() -> int:\n"
    "    return 0\n"
    "\n"
    "\n"
    'if __name__ == "__main__":\n'
    "    sys.exit(main())\n"
)


@pytest.fixture(name="another_checkout")
def another_checkout_fixture(tmp_path: Path) -> Path:
    """A checkout shaped like `main`: the scripts as they stood before this branch.

    Built in a fixture rather than in the test body so a build that stops working
    is an ERROR and not a silent pass. It holds `lefthook.yml`, which is what
    `tests.repo_paths.find_repo_root` demands of an override, and the two check
    scripts as they stood before this branch -- where `fix_coverage_refs.py` does
    not exist and `pr_fix_coverage_check.py` has no `PREVENTION_SHAPE`. That is
    exactly what the criteria check read when it reran these tests against the
    primary checkout. `pr_ux_section_check.py` is copied from this checkout, since
    this branch does not change it.
    """
    other = tmp_path / "another-checkout"
    scripts = other / ".github" / "scripts"
    scripts.mkdir(parents=True)
    (other / "lefthook.yml").write_text("# a checkout predating this branch\n")
    own_scripts = OWN_CHECKOUT_ROOT / ".github" / "scripts"
    (scripts / "pr_ux_section_check.py").write_text(
        (own_scripts / "pr_ux_section_check.py").read_text()
    )
    (scripts / "pr_fix_coverage_check.py").write_text(_FIX_COVERAGE_CHECK_BEFORE_THIS_BRANCH)
    assert not (scripts / "fix_coverage_refs.py").exists()
    assert "PREVENTION_SHAPE" not in (scripts / "pr_fix_coverage_check.py").read_text()
    return other


#: Imports each named module in turn and prints ``{module: _ROOT}`` as JSON, or
#: the import's own error for one that cannot load. One interpreter for all of
#: them: each import pulls in the same package, and four cold starts of it cost
#: the test twice the per-test ceiling (``tests/slow_test_ceiling.py``).
_PRINT_ROOTS = """
import importlib, json, sys
seen = {}
for name in sys.argv[1:]:
    try:
        seen[name] = str(importlib.import_module(name)._ROOT)
    except Exception as exc:  # reported per module, below, as what it saw
        seen[name] = f"import failed: {type(exc).__name__}: {exc}"
print(json.dumps(seen))
"""


def _roots_seen_by(modules: tuple[str, ...], override: Path) -> dict[str, str]:
    """Each ``module._ROOT`` as imported in one process told to use ``override``."""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _PRINT_ROOTS, *modules],
        cwd=str(OWN_CHECKOUT_ROOT / "server"),
        env={**os.environ, "LOREGARDEN_REPO_ROOT": str(override)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, f"the import probe itself failed: {done.stderr.strip()}"
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.slow(
    reason="imports four test modules in a fresh interpreter with the override set, which is the property under test; tests.test_fix_coverage alone pulls in loregarden.mcp.tools (~2.6s)"
)
def test_these_tests_read_their_own_checkout_whatever_the_process_was_told(another_checkout):
    """The criteria check that runs before the gate inherits ``LOREGARDEN_REPO_ROOT``
    naming the primary checkout while ``cwd`` is the ticket's worktree
    (``tests/repo_paths.py`` docstring names this exact case as why
    ``OWN_CHECKOUT_ROOT`` exists). A module that reads a file *this branch* committed
    through ``REPO_ROOT`` follows that override and reads the other tree, where the
    file is absent -- so it goes red the moment the gate reruns it, after passing
    locally where no override is set.

    This asserts the pattern rather than one module, so a fix cannot land on the two
    that go red and leave the two that do not. Those two are the worse case: the file
    they read exists in the other checkout too, just without this branch's change, so
    their conformance assertion passes while comparing this branch's record against a
    different checkout's PR check.
    """
    expected = str(OWN_CHECKOUT_ROOT)

    seen = _roots_seen_by(MODULES_READING_THIS_TREE, another_checkout)

    wrong = {module: root for module, root in seen.items() if root != expected}
    assert not wrong, (
        f"these modules followed LOREGARDEN_REPO_ROOT={another_checkout} instead of "
        f"reading their own checkout {expected}; bind _ROOT to OWN_CHECKOUT_ROOT: {wrong}"
    )


# =========================================================================== #
# lg-carry-product-3010 R7 — the second consumer: asserted_not_proven
# =========================================================================== #

#: The third module that needed to know what a test reference looks like. It
#: carried its own python-only `_TEST_REF`, which is exactly the duplication
#: lg-carry-product-1384 removed between the record and the PR check.
ANP_SCHEMAS = _ROOT / "server" / "loregarden" / "services" / "asserted_not_proven" / "schemas.py"


def _anp_schemas() -> ModuleType:
    from loregarden.services.asserted_not_proven import schemas

    return schemas


def test_asserted_not_proven_defines_no_ref_shape_of_its_own():
    """R7. The same assertion `test_the_record_defines_no_ref_shape_of_its_own`
    makes about `fix_coverage.py`, now that a third module reads the shape.

    `_TEST_REF` must be GONE, not kept beside the shared module: a local copy
    that happens to agree today is the drift this consolidation removes, and a
    python-only local copy is this ticket's defect itself.
    """
    source = ANP_SCHEMAS.read_text(encoding="utf-8")

    assert re.search(r"(?<![\w.])_TEST_REF\b", source) is None, (
        "_TEST_REF must be gone, not kept beside the shared patterns"
    )
    inlined = [literal for literal in _compiled_literals(source) if "::" in literal]
    assert inlined == [], f"schemas.py compiles a ref pattern of its own: {inlined}"
    assert _patterns_by_role(_anp_schemas()) == {}, (
        "schemas.py holds a ref pattern of its own; it must reach the shared ones"
    )


def test_asserted_not_proven_reaches_the_patterns_the_pr_check_holds():
    """R7. Not equal copies — the same objects, through the one load path.

    `fix_coverage.load_refs` is the single loader whose `sys.modules` identity
    `test_the_one_module_instance_is_shared_through_sys_modules` already pins.
    A second `spec_from_file_location` in `asserted_not_proven` would produce a
    second module instance that passes every behavioural assertion and then
    drifts silently, which is the failure mode this whole module exists for.
    """
    shared = _patterns_by_role(service.load_refs(SERVICE))
    exposed = _patterns_by_role(service)

    assert {"python", "jest"} <= set(exposed), (
        "`services/fix_coverage.py` must expose the python and jest ref patterns, "
        "because `asserted_not_proven/schemas.py` reaches them through it (R7)"
    )
    for role in ("python", "jest"):
        assert exposed[role] is shared[role], (
            f"fix_coverage's {role} ref pattern is not the object the PR check holds; "
            "both must come from one `load_refs` instance"
        )
    source = ANP_SCHEMAS.read_text(encoding="utf-8")
    assert "fix_coverage" in source, (
        "schemas.py must reach the shared patterns through loregarden.services.fix_coverage"
    )


def test_the_shared_patterns_are_unanchored_at_source_which_is_why_the_consumer_anchors():
    """R9's reason, asserted rather than asserted-about.

    The docstring in `asserted_not_proven/schemas.py` says the `fullmatch`
    anchoring is that module's own addition because both shared patterns are
    `.search` patterns at source. That is a claim about this module's objects,
    so it is checked here: if a later change anchors them centrally, the
    consumer's docstring becomes wrong and this goes red.
    """
    shared = _patterns_by_role(service.load_refs(SERVICE))

    assert shared["python"].search(f"TODO {PY_REF}") is not None
    assert shared["python"].fullmatch(f"TODO {PY_REF}") is None
    assert shared["jest"].search(f"TODO {JEST_REF}") is not None
    assert shared["jest"].fullmatch(f"TODO {JEST_REF}") is None


def test_the_asserted_not_proven_module_says_which_spellings_it_takes_and_why():
    """R9. A reviewer must not have to open `fix_coverage.py` or `listing.py` to
    learn which spellings this field accepts, that the patterns are shared, that
    the anchoring is local, or that the closability resolver was extended with
    them. Nothing else goes red if R9 is skipped, which is why this is here;
    the assertions are on SYMBOL names, not on prose wording.
    """
    docstring = _anp_schemas().__doc__ or ""

    for owed in ("PY_TEST_REF", "JEST_TEST_REF", "fullmatch", "fix_coverage"):
        assert owed in docstring, f"the module docstring never mentions {owed}"
    assert "closab" in docstring or "owed_test_resolves" in docstring, (
        "the docstring must say the closability resolver was extended too: accepting a "
        "jest pointer without it files claims that can never be closed"
    )
