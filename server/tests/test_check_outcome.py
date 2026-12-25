"""One could-not-run vocabulary, defined once, and a runner exit of 69 called by its name.

R3 of the spec (artifact d9a500b4, A3.1-A3.5). Four words for a check's outcome
already exist at three layers in this tree — `GateOutcome`
(`models/domain/gate_enums.py`), `judge_test_run`'s four run outcomes, and
`workspace-gates.sh`'s 0/1/69 — and a fourth copy is the risk this requirement
creates. So these tests pin that `.lefthook/scripts/check_outcome.py` is the ONE
definition and that every consumer resolves it from there, not that some module
happens to hold an equal number.

The behavioural half is `judge_test_run`: today `_judge` labels ANY non-zero
runner exit `FAILED` and forwards it, so a runner that exited 69 because it
could not run is reported with the word that routes it to the stage's own agent
— the exact collapse `GateOutcome.UNAVAILABLE` was split out of `FAILED` to stop
(`gate_enums.py:35-41`: "no agent can install a toolchain it cannot see").
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

HOOKS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
CI_SCRIPTS = OWN_CHECKOUT_ROOT / ".github" / "scripts"
OUTCOME_SOURCE = HOOKS / "check_outcome.py"

#: Every module expected to resolve the vocabulary from the one definition.
#: `gate_enums.py` is deliberately absent: the spec keeps a pointer comment
#: there, not an import, because the domain model must not be imported by a hook.
CONSUMERS = (
    HOOKS / "judge_test_run.py",
    CI_SCRIPTS / "suite_timing.py",
    OWN_CHECKOUT_ROOT / "server" / "tests" / "unavailable_register.py",
)

#: The four words, and no fifth. Spelled out here rather than read off the enum,
#: so adding a member fails this test instead of widening it.
MEMBERS = ("PASSED", "FAILED", "COULD_NOT_RUN", "IN_FLIGHT")


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="check_outcome", scope="module")
def check_outcome_fixture() -> ModuleType:
    return _load(OUTCOME_SOURCE)


@pytest.fixture(name="judge", scope="module")
def judge_fixture() -> ModuleType:
    return _load(HOOKS / "judge_test_run.py")


@pytest.fixture(name="sources", scope="module")
def sources_fixture() -> dict[Path, str]:
    """Every consumer's text, read once. A missing one is a failure, never a skip."""
    return {path: path.read_text(encoding="utf-8") for path in CONSUMERS}


# -- A3.1: exactly four members, and one EX_UNAVAILABLE ------------------------------


def test_the_vocabulary_has_exactly_four_members(check_outcome):
    """A fifth word is a second answer to the question this module exists to settle."""
    assert [member.name for member in check_outcome.CheckOutcome] == list(MEMBERS)


def test_every_member_has_a_distinct_value(check_outcome):
    """Two members sharing a value reads as four words and behaves as three."""
    values = [member.value for member in check_outcome.CheckOutcome]

    assert len(set(values)) == len(MEMBERS)
    assert all(isinstance(value, str) and value for value in values)


def test_the_unavailable_exit_code_is_the_sysexits_one(check_outcome):
    assert check_outcome.EX_UNAVAILABLE == 69


def test_the_judge_takes_its_unavailable_code_from_the_one_definition(check_outcome, judge):
    assert judge.EX_UNAVAILABLE == check_outcome.EX_UNAVAILABLE


# -- A3.2: one definition, resolved by every consumer --------------------------------


def test_every_consumer_imports_the_vocabulary(sources):
    """Naming it is the whole point: a consumer that re-spells 69 is a second definition.

    Asserted on the source rather than on an imported object because each
    consumer is loaded by path (a hook, a CI script, a test plugin), so two
    loads of the same file are two objects and an identity check would pass
    for a copy.
    """
    missing = [str(path) for path, text in sources.items() if "check_outcome" not in text]

    assert missing == [], f"these must resolve the vocabulary from check_outcome.py: {missing}"


def test_no_consumer_redeclares_the_unavailable_code(sources):
    """The mutation this kills: importing the module and keeping the old literal beside it."""
    redeclared = [
        str(path)
        for path, text in sources.items()
        for line in text.splitlines()
        if "EX_UNAVAILABLE" in line and "69" in line and "import" not in line
    ]

    assert redeclared == [], f"these hold their own copy of the code: {redeclared}"


def test_no_consumer_redeclares_the_outcome_words(sources):
    """A consumer with its own enum of the same four words is the fourth copy, not the first."""
    own_enums = [
        str(path)
        for path, text in sources.items()
        if sum(f'"{word.lower()}"' in text or f"'{word.lower()}'" in text for word in MEMBERS) >= 3
        and "class CheckOutcome" in text
    ]

    assert own_enums == []


# -- A3.3: a runner exit of 69 is reported with the could-not-run word -----------------


def _judged(judge, monkeypatch, tmp_path: Path, *, runner_exit: int, count: int = 7):
    """`(exit code, the one line)` for a pytest run whose collection recorded `count`."""
    recorded = tmp_path / "count.json"
    recorded.write_text(f'{{"count": {count}}}', encoding="utf-8")
    monkeypatch.setenv(judge.COUNT_ENV, str(recorded))
    monkeypatch.delenv(judge.DECLARE_ENV, raising=False)
    code, line, _report = judge._judge("pytest", runner_exit, None, "the test step")
    return code, line


def test_a_runner_that_could_not_run_is_not_called_a_failure(judge, monkeypatch, tmp_path):
    """69 from the runner means the tools were not there; FAILED sends that to an agent."""
    code, line = _judged(judge, monkeypatch, tmp_path, runner_exit=69)

    assert code == judge.EX_UNAVAILABLE
    assert judge.UNAVAILABLE in line
    assert judge.FAILED not in line


def test_a_real_failure_is_still_called_a_failure(judge, monkeypatch, tmp_path):
    """The regression guard on the test above: only 69 changes word, not every exit."""
    code, line = _judged(judge, monkeypatch, tmp_path, runner_exit=1)

    assert (code, judge.FAILED in line) == (1, True)
    assert judge.UNAVAILABLE not in line


@pytest.mark.parametrize("runner_exit", [2, 5, 70, 130])
def test_only_sixty_nine_reads_as_could_not_run(judge, monkeypatch, tmp_path, runner_exit):
    """Kills "treat every exit over 1 as unavailable", which also passes the test above."""
    code, line = _judged(judge, monkeypatch, tmp_path, runner_exit=runner_exit)

    assert judge.UNAVAILABLE not in line
    assert code != 0


def test_the_could_not_run_line_still_names_what_ran(judge, monkeypatch, tmp_path):
    """A could-not-run that drops the count reports less than the FAILED line it replaced."""
    _code, line = _judged(judge, monkeypatch, tmp_path, runner_exit=69, count=7)

    assert "7" in line and "69" in line


def test_a_recorded_zero_still_outranks_a_sixty_nine(judge, monkeypatch, tmp_path):
    """The judge's frozen order survives: an empty run is verified-nothing, not unavailable."""
    recorded = tmp_path / "count.json"
    recorded.write_text('{"count": 0}', encoding="utf-8")
    monkeypatch.setenv(judge.COUNT_ENV, str(recorded))
    monkeypatch.delenv(judge.DECLARE_ENV, raising=False)

    code, line, _report = judge._judge("pytest", 69, None, "step")

    assert (code, judge.NOTHING in line) == (judge.EX_NOTHING, True)


# -- A3.5: it parses under 3.9 and imports nothing outside the standard library --------


def test_the_vocabulary_parses_under_python_3_9():
    """A hook's bare `python3` is 3.9 on macOS; a 3.10 construct fails every push."""
    source = OUTCOME_SOURCE.read_text(encoding="utf-8")

    ast.parse(source, feature_version=(3, 9))


def test_the_vocabulary_imports_only_the_standard_library():
    """Two of its three consumers cannot import this repo's domain model at all."""
    tree = ast.parse(OUTCOME_SOURCE.read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if type(node) is ast.Import:
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif type(node) is ast.ImportFrom and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])

    outside = sorted(root for root in roots if root not in sys.stdlib_module_names)
    assert outside == [], f"check_outcome.py must stay stdlib-only; it imports {outside}"


def test_the_docstring_names_the_layers_that_already_carry_the_word():
    """A fourth could-not-run word that does not say where it sits is the risk, not the fix."""
    docstring = ast.get_docstring(ast.parse(OUTCOME_SOURCE.read_text(encoding="utf-8"))) or ""

    for cited in ("GateOutcome", "judge_test_run", "workspace-gates.sh"):
        assert cited in docstring, f"the docstring must cite {cited} as the layer it is not"
