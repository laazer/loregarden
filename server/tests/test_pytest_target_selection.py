"""Pre-push test selection: which tests can the pushed commits actually break?

The full suite is minutes, so pre-push runs only the tests that reach the
changed modules. That trade is only safe while the fallbacks hold: every case
the selector cannot map has to widen to the full suite, never narrow to a fast
green. These tests pin the fallbacks first and the graph second.
"""

import ast
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.source_ast import trees_reused_by

#: One worker for the whole module: `_real_repo_selection` walks this repository's import graph, a module fixture
#: each worker would otherwise build again. Every `-n` run passes `--dist loadgroup`
#: (CI, server-tests.sh, Taskfile); without it the mark is inert.
pytestmark = pytest.mark.xdist_group("test_pytest_target_selection")

_ROOT = OWN_CHECKOUT_ROOT
_SELECTOR = _ROOT / ".lefthook" / "scripts" / "select_pytest_targets.py"
_SCRUBBED_ENV = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}


def _load():
    spec = importlib.util.spec_from_file_location("select_pytest_targets", _SELECTOR)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


selector = _load()


# --------------------------------------------------------------------------- #
# fallbacks: everything unmappable must widen, never narrow
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "path",
    [
        "server/tests/conftest.py",
        "server/tests/factories.py",
        "server/tests/worktree_helpers.py",
        "server/tests/hermetic.gitconfig",
        "server/pyproject.toml",
        "server/loregarden/data/seed.json",
        ".gitignore",
        ".lefthook/lefthook-local.yml",
        "agent_context/orchestration/default.yaml",
        "agent_context/workflows/default.yaml",
        "agent_context/README.md",
    ],
)
def test_unmappable_change_runs_everything(path):
    assert selector.full_suite_reason([path]) is not None


@pytest.mark.parametrize("name", ["lefthook.yml", "Taskfile.yml"])
def test_a_repo_file_read_by_name_selects_the_tests_naming_it(chain_repo: Path, name):
    tests = chain_repo / "server" / "tests"
    (tests / "test_hook.py").write_text(f'CONFIG = "{name}"\n', encoding="utf-8")
    scripts = chain_repo / "scripts"
    scripts.mkdir()
    (scripts / "gate.sh").write_text(f"grep x {name}\n", encoding="utf-8")
    (tests / "test_gate.py").write_text('GATE = "gate.sh"\n', encoding="utf-8")
    assert selector.full_suite_reason([name]) is None
    assert _names(selector.select(chain_repo, [name])) == {"test_hook.py", "test_gate.py"}


def test_the_hook_config_selects_the_tests_that_check_it(_real_repo_selection):
    selected = _real_repo_selection["lefthook.yml"]
    assert {
        "test_lefthook_hook_order.py",
        "test_lefthook_globs.py",
        "test_capacity_run.py",
        "test_pass_receipt.py",
    } <= selected


@pytest.mark.parametrize(
    "paths",
    [
        ["server/loregarden/services/doctor.py"],
        ["server/tests/test_doctor.py"],
        ["client/src/App.tsx"],  # jest's problem, not pytest's
        ["server/loregarden/services/doctor.py", "client/src/App.tsx"],
        ["agent_context/agents/misc_agents/repair_v1.md"],
        ["agent_context/skills/refactor/SKILL.md"],
        [".lefthook/scripts/sync-deps.sh"],
        ["scripts/reload-backend.sh", "server/loregarden/services/doctor.py"],
        ["CLAUDE.md"],
        [".github/pull_request_template.md", "docs/tauri.md"],
        ["server/tests/fixtures/run_75d1f3_tool_calls.jsonl"],
    ],
)
def test_mappable_change_is_narrowed(paths):
    assert selector.full_suite_reason(paths) is None


# --------------------------------------------------------------------------- #
# the import graph
# --------------------------------------------------------------------------- #


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    pkg = tmp_path / "server" / "loregarden" / "services"
    pkg.mkdir(parents=True)
    (tmp_path / "server" / "loregarden" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "leaf.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg / "middle.py").write_text("from loregarden.services.leaf import VALUE\n", encoding="utf-8")
    (pkg / "unrelated.py").write_text("OTHER = 2\n", encoding="utf-8")

    tests = tmp_path / "server" / "tests"
    tests.mkdir()
    (tests / "test_middle.py").write_text(
        "from loregarden.services import middle\n\ndef test_x():\n    assert middle\n",
        encoding="utf-8",
    )
    (tests / "test_unrelated.py").write_text(
        "from loregarden.services import unrelated\n\ndef test_y():\n    assert unrelated\n",
        encoding="utf-8",
    )
    (tests / "test_dynamic.py").write_text(
        "import importlib\n\ndef test_z():\n"
        '    assert importlib.import_module("loregarden.services.leaf")\n',
        encoding="utf-8",
    )
    return tmp_path


def _names(paths) -> set[str]:
    return {p.name for p in paths}


def test_transitive_import_is_selected(fake_repo: Path):
    """test_middle imports middle, which imports leaf. Changing leaf must select it."""
    selected = selector.select(fake_repo, ["server/loregarden/services/leaf.py"])
    assert "test_middle.py" in _names(selected)
    assert "test_unrelated.py" not in _names(selected)


def test_string_reference_counts_as_an_import(fake_repo: Path):
    """importlib.import_module("loregarden.x") is invisible to an import-only walk."""
    selected = selector.select(fake_repo, ["server/loregarden/services/leaf.py"])
    assert "test_dynamic.py" in _names(selected)


def test_select_direct_keeps_only_the_tests_importing_the_module_themselves(fake_repo: Path):
    """test_middle reaches leaf only through middle, so the direct ring drops it;
    test_dynamic names leaf itself (a string import counts) and stays."""
    selected = selector.select_direct(fake_repo, ["server/loregarden/services/leaf.py"])
    assert _names(selected) == {"test_dynamic.py"}
    assert set(selected) <= set(selector.select(fake_repo, ["server/loregarden/services/leaf.py"]))


def test_select_direct_ignores_changed_tests_and_non_modules(fake_repo: Path):
    assert selector.select_direct(fake_repo, ["server/tests/test_unrelated.py"]) == []


def test_changed_test_file_runs_itself(fake_repo: Path):
    selected = selector.select(fake_repo, ["server/tests/test_unrelated.py"])
    assert _names(selected) == {"test_unrelated.py"}


def test_deleted_test_file_is_not_selected(fake_repo: Path):
    """pytest reports a missing path as an error, and a stale name would abort the run."""
    selected = selector.select(fake_repo, ["server/tests/test_gone.py"])
    assert selected == []


@pytest.fixture
def helper_repo(fake_repo: Path) -> Path:
    """Two helpers, one built on the other, each with a test importing it."""
    tests = fake_repo / "server" / "tests"
    (tests / "base_helpers.py").write_text("BASE = 1\n", encoding="utf-8")
    (tests / "built_helpers.py").write_text(
        "from tests.base_helpers import BASE\n\nBUILT = BASE\n", encoding="utf-8"
    )
    (tests / "test_base.py").write_text(
        "from tests.base_helpers import BASE\n\ndef test_b():\n    assert BASE\n",
        encoding="utf-8",
    )
    (tests / "test_built.py").write_text(
        "from tests.built_helpers import BUILT\n\ndef test_c():\n    assert BUILT\n",
        encoding="utf-8",
    )
    return fake_repo


def test_a_changed_helper_runs_its_importers_not_itself(helper_repo: Path):
    """pytest collects nothing from a helper and exits 5: listing one failed the push."""
    selected = selector.select(helper_repo, ["server/tests/built_helpers.py"])
    assert _names(selected) == {"test_built.py"}


def test_a_helper_reaches_tests_through_the_helpers_importing_it(helper_repo: Path):
    ranked = selector.run_first(helper_repo, ["server/tests/base_helpers.py"])
    assert [p.name for p in ranked] == ["test_base.py", "test_built.py"]


def test_a_deleted_helper_still_runs_what_imported_it(helper_repo: Path):
    (helper_repo / "server" / "tests" / "built_helpers.py").unlink()
    selected = selector.select(helper_repo, ["server/tests/built_helpers.py"])
    assert _names(selected) == {"test_built.py"}


_FIXTURE = "server/tests/fixtures/run_tool_calls.jsonl"


def test_a_fixture_selects_the_tests_naming_it_and_the_importers_of_helpers_naming_it(
    helper_repo: Path,
):
    """lg-hive-office-2784: two new fixture files sent its landing to the full suite."""
    tests = helper_repo / "server" / "tests"
    (tests / "test_payload.py").write_text(
        'from pathlib import Path\n\nPAYLOAD = Path(__file__).parent / "fixtures" / '
        '"run_tool_calls.jsonl"\n',
        encoding="utf-8",
    )
    (tests / "base_helpers.py").write_text(
        'FIXTURES = "fixtures"\nRUN = "run_tool_calls.jsonl"\n', encoding="utf-8"
    )
    selected = selector.select(helper_repo, [_FIXTURE])
    assert _names(selected) == {"test_payload.py", "test_base.py", "test_built.py"}


def test_a_deleted_fixture_still_selects_what_named_it(helper_repo: Path):
    tests = helper_repo / "server" / "tests"
    (tests / "test_payload.py").write_text('RUN = "run_tool_calls.jsonl"\n', encoding="utf-8")
    assert _names(selector.select(helper_repo, [_FIXTURE])) == {"test_payload.py"}


def test_every_file_conftest_names_under_the_tests_tree_changes_every_test():
    """A fixture conftest reads is not a fixture: changing it changes every test."""
    tests = _ROOT / "server" / "tests"
    conftest = (tests / "conftest.py").read_text(encoding="utf-8")
    named = {
        path.name
        for path in tests.rglob("*")
        if path.is_file() and path.suffix != ".py" and path.name in conftest
    }
    assert named, "conftest names no data file: this test checks nothing"
    assert named <= selector._SHARED_TEST_FILES


@pytest.fixture
def chain_repo(tmp_path: Path) -> Path:
    """base <- one <- two <- three, each with a test; `far` is reached only from three."""
    pkg = tmp_path / "server" / "loregarden"
    tests = tmp_path / "server" / "tests"
    pkg.mkdir(parents=True)
    tests.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    imports = {"base": "far", "one": "base", "two": "one", "three": "two", "alone": "", "far": ""}
    for name, imported in imports.items():
        body = f"from loregarden import {imported}\n" if imported else ""
        (pkg / f"{name}.py").write_text(body, encoding="utf-8")
    for name in ("base", "one", "two", "three"):
        (tests / f"test_{name}.py").write_text(f"from loregarden import {name}\n", encoding="utf-8")
    return tmp_path


def _selected(repo: Path, *modules: str, limit: int | None = None) -> list[str]:
    paths = [f"server/loregarden/{name}.py" for name in modules]
    return [path.name for path in selector.run_first(repo, paths, limit)]


def test_the_nearest_tests_are_those_within_two_imports(chain_repo: Path):
    assert _selected(chain_repo, "base", limit=2) == ["test_base.py", "test_one.py"]


def test_without_a_limit_every_test_the_change_reaches_is_kept_closest_first(chain_repo: Path):
    expected = ["test_base.py", "test_one.py", "test_two.py", "test_three.py"]
    assert _selected(chain_repo, "base") == expected


def test_a_module_with_no_test_that_near_keeps_its_nearest(chain_repo: Path):
    (chain_repo / "server" / "tests" / "test_base.py").unlink()
    (chain_repo / "server" / "tests" / "test_one.py").unlink()
    assert _selected(chain_repo, "base", limit=2) == ["test_two.py"]


def test_a_well_covered_module_does_not_hide_one_that_is_not(chain_repo: Path):
    """`three` has a test of its own; `far`'s nearest is two imports away, and counts."""
    (chain_repo / "server" / "tests" / "test_base.py").unlink()
    (chain_repo / "server" / "tests" / "test_one.py").unlink()
    assert _selected(chain_repo, "far", "three", limit=2) == ["test_three.py", "test_two.py"]


def test_a_test_reading_the_packages_source_runs_whatever_module_changed(chain_repo: Path):
    (chain_repo / "server" / "tests" / "test_tree.py").write_text(
        'import pathlib\n\nFILES = pathlib.Path("loregarden").rglob("*.py")\n', encoding="utf-8"
    )
    assert "test_tree.py" in _selected(chain_repo, "base", limit=2)


def test_a_test_globbing_other_files_does_not(chain_repo: Path):
    (chain_repo / "server" / "tests" / "test_tree.py").write_text(
        'import pathlib\n\nFILES = pathlib.Path("loregarden").rglob("*.sql")\n', encoding="utf-8"
    )
    assert "test_tree.py" not in _selected(chain_repo, "base", limit=2)


def test_a_test_naming_the_changed_file_runs_with_its_importers(chain_repo: Path):
    """test_hold_line reads builtin_orchestrator.py and imports nothing that does."""
    (chain_repo / "server" / "tests" / "test_about.py").write_text(
        'SOURCE = "base.py"\n', encoding="utf-8"
    )
    assert _selected(chain_repo, "base", limit=2) == [
        "test_about.py",
        "test_base.py",
        "test_one.py",
    ]


def test_a_test_is_as_near_as_its_nearest_import(chain_repo: Path):
    (chain_repo / "server" / "tests" / "test_wide.py").write_text(
        "from loregarden import base, three\n", encoding="utf-8"
    )
    assert "test_wide.py" in _selected(chain_repo, "base", limit=1)


def test_source_readers_alone_are_no_evidence_a_test_reaches_the_change(chain_repo: Path):
    (chain_repo / "server" / "tests" / "test_tree.py").write_text(
        'import pathlib\n\nFILES = pathlib.Path("loregarden").rglob("*.py")\n', encoding="utf-8"
    )
    assert _selected(chain_repo, "alone", limit=2) == []


def test_a_source_reader_is_not_handed_to_mutation_testing(chain_repo: Path):
    """It fails on any edit to what it reads, which would count as killing every mutant."""
    (chain_repo / "server" / "tests" / "test_tree.py").write_text(
        'import pathlib\n\nFILES = pathlib.Path("loregarden").rglob("*.py")\n', encoding="utf-8"
    )
    assert "test_tree.py" not in _names(selector.select(chain_repo, ["server/loregarden/base.py"]))


@pytest.fixture
def hub_repo(chain_repo: Path) -> Path:
    """A package re-exporting two modules, and a test importing a name from each."""
    hub = chain_repo / "server" / "loregarden" / "hub"
    hub.mkdir()
    (hub / "__init__.py").write_text(
        "from loregarden.hub.cats import *\nfrom loregarden.hub.dogs import Dog, OTHER as KENNEL\n",
        encoding="utf-8",
    )
    (hub / "cats.py").write_text("class Cat: ...\nPURR: str = 'r'\nCLAW = 1\n", encoding="utf-8")
    (hub / "dogs.py").write_text("class Dog: ...\nOTHER = 2\n", encoding="utf-8")
    tests = chain_repo / "server" / "tests"
    for name, imported in {
        "cat": "Cat",
        "purr": "PURR",
        "claw": "CLAW",
        "dog": "Dog",
        "kennel": "KENNEL",
        "unknown": "Elsewhere",
    }.items():
        (tests / f"test_{name}.py").write_text(
            f"from loregarden.hub import {imported}\n", encoding="utf-8"
        )
    (tests / "test_whole.py").write_text("import loregarden.hub\n", encoding="utf-8")
    return chain_repo


def test_a_name_from_a_package_reaches_the_module_that_defines_it(hub_repo: Path):
    """Importing `Ticket` from models.domain is not importing every enum beside it."""
    cats = {"test_cat.py", "test_purr.py", "test_claw.py", "test_whole.py", "test_unknown.py"}
    assert set(_selected(hub_repo, "hub/cats")) == cats
    dogs = {"test_dog.py", "test_kennel.py", "test_whole.py", "test_unknown.py"}
    assert set(_selected(hub_repo, "hub/dogs")) == dogs


def test_a_packages_own_file_reaches_everything_imported_from_it(hub_repo: Path):
    everyone = {
        "test_cat.py",
        "test_purr.py",
        "test_claw.py",
        "test_dog.py",
        "test_kennel.py",
        "test_whole.py",
        "test_unknown.py",
    }
    assert set(_selected(hub_repo, "hub/__init__")) == everyone


@pytest.mark.parametrize(
    ("named_base", "reach"),
    [("", "--nearest --budget 40"), ("origin/main", "--nearest --budget 300")],
    ids=["push", "landing"],
)
def test_a_push_and_a_landing_run_the_nearest_each_on_its_own_budget(named_base, reach):
    result = subprocess.run(
        ["bash", "-euc", 'source "$0"; printf "%s" "${SELECT_REACH[@]+${SELECT_REACH[*]}}"']
        + [str(_ROOT / ".lefthook" / "scripts" / "push-base.sh")],
        capture_output=True,
        text=True,
        env=_SCRUBBED_ENV | {"LOREGARDEN_TESTS_BASE": named_base},
        check=True,
    )
    assert result.stdout == reach
    for script in ("server-tests.sh", "push-prerequisites.sh"):
        text = (_ROOT / ".lefthook" / "scripts" / script).read_text(encoding="utf-8")
        calls = [line for line in text.splitlines() if "--repo " in line and "--base " in line]
        assert calls and all('${SELECT_REACH[@]+"${SELECT_REACH[@]}"}' in line for line in calls)


def _source_push_base(**env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-euc", 'source "$0"; printf "%s" "${SELECT_REACH[*]}"']
        + [str(_ROOT / ".lefthook" / "scripts" / "push-base.sh")],
        capture_output=True,
        text=True,
        env=_SCRUBBED_ENV | {"LOREGARDEN_TESTS_BASE": ""} | env,
        check=False,
    )


def test_a_push_takes_its_file_budget_from_the_environment():
    result = _source_push_base(LOREGARDEN_PUSH_TEST_FILES="7")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "--nearest --budget 7"


@pytest.mark.parametrize("budget", ["0", "-3", "forty", "4 0", "1.5"])
def test_a_bad_push_file_budget_fails_the_push(budget):
    result = _source_push_base(LOREGARDEN_PUSH_TEST_FILES=budget)
    assert result.returncode != 0
    assert "LOREGARDEN_PUSH_TEST_FILES" in result.stderr


def test_a_landing_takes_its_file_budget_from_the_environment_and_ignores_the_pushes():
    result = _source_push_base(
        LOREGARDEN_TESTS_BASE="origin/main",
        LOREGARDEN_LAND_TEST_FILES="120",
        LOREGARDEN_PUSH_TEST_FILES="7",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "--nearest --budget 120"


@pytest.mark.parametrize("budget", ["0", "-3", "forty", "4 0", "1.5"])
def test_a_bad_landing_file_budget_refuses_to_run(budget):
    result = _source_push_base(
        LOREGARDEN_TESTS_BASE="origin/main", LOREGARDEN_LAND_TEST_FILES=budget
    )
    assert result.returncode != 0
    assert "LOREGARDEN_LAND_TEST_FILES" in result.stderr


@pytest.fixture
def client_reader_repo(fake_repo: Path) -> Path:
    """`fake_repo` plus tests that read the client tree, and one that only says the word."""
    tests = fake_repo / "server" / "tests"
    (tests / "test_reads_client.py").write_text(
        "from pathlib import Path\n\n"
        'ROOT = Path(__file__).parents[2] / "client"\n\n'
        "def test_c():\n    assert ROOT\n",
        encoding="utf-8",
    )
    (tests / "test_reads_package_json.py").write_text(
        'def test_p():\n    assert "client/package.json"\n', encoding="utf-8"
    )
    (tests / "test_says_client_id.py").write_text(
        'def test_i():\n    assert {"client_id": 1, "who": "api client"}\n', encoding="utf-8"
    )
    # A package module naming the client tree is NOT followed: in this repo
    # every such module names some workspace's tree, not this repo's client.
    (fake_repo / "server" / "loregarden" / "services" / "unrelated.py").write_text(
        'OTHER = 2\nSCOPE = ("client",)\n', encoding="utf-8"
    )
    return fake_repo


def test_client_change_selects_the_tests_that_read_the_client_tree(client_reader_repo: Path):
    """A client-only diff once selected zero, which meant the whole server suite."""
    selected = selector.select(client_reader_repo, ["client/src/App.tsx"])
    assert _names(selected) == {"test_reads_client.py", "test_reads_package_json.py"}


def test_client_and_server_change_selects_both(client_reader_repo: Path):
    selected = selector.select(
        client_reader_repo, ["client/src/App.tsx", "server/loregarden/services/leaf.py"]
    )
    assert _names(selected) == {
        "test_reads_client.py",
        "test_reads_package_json.py",
        "test_middle.py",
        "test_dynamic.py",
    }


def test_server_only_change_does_not_pull_in_client_readers(client_reader_repo: Path):
    selected = selector.select(client_reader_repo, ["server/loregarden/services/leaf.py"])
    assert "test_reads_client.py" not in _names(selected)


ROLE = "agent_context/agents/misc_agents/role_v1.md"
SKILL = "agent_context/skills/sorting/SKILL.md"


@pytest.fixture
def prose_repo(fake_repo: Path) -> Path:
    """`fake_repo` plus agent prose, the modules naming it, and tests at each distance."""
    for rel in (ROLE, SKILL, "agent_context/agents/misc_agents/other_v1.md"):
        (fake_repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (fake_repo / rel).write_text("# prose\n", encoding="utf-8")
    pkg = fake_repo / "server" / "loregarden" / "services"
    (pkg / "roles.py").write_text('ROLE_FILE = "agents/misc_agents/role_v1.md"\n', encoding="utf-8")
    (pkg / "skills.py").write_text('SKILL_FILE = "SKILL.md"\n', encoding="utf-8")
    (pkg / "wrapper.py").write_text("from loregarden.services import roles\n", encoding="utf-8")
    tests = fake_repo / "server" / "tests"
    bodies = {
        "test_roles.py": "from loregarden.services import roles\n",
        "test_skills.py": "from loregarden.services import skills\n",
        # Two hops from the reader: every DB test is, through init_db.
        "test_wrapper.py": "from loregarden.services import wrapper\n",
        "test_reads_tree.py": 'from pathlib import Path\nROOT = Path("agent_context")\n',
        "test_names_role.py": 'ROLE = "role_v1.md"\n',
    }
    for name, body in bodies.items():
        (tests / name).write_text(f"{body}\ndef test_t():\n    pass\n", encoding="utf-8")
    return fake_repo


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        pytest.param(
            ROLE, {"test_roles.py", "test_reads_tree.py", "test_names_role.py"}, id="role"
        ),
        pytest.param(SKILL, {"test_skills.py", "test_reads_tree.py"}, id="skill-by-glob"),
        pytest.param(
            "agent_context/agents/misc_agents/other_v1.md", {"test_reads_tree.py"}, id="unnamed"
        ),
    ],
)
def test_agent_prose_selects_the_tests_that_read_it(prose_repo: Path, changed, expected):
    """Editing one role file once ran every test in the suite."""
    assert _names(selector.select(prose_repo, [changed])) == expected


def test_agent_prose_and_a_module_change_select_both(prose_repo: Path):
    selected = selector.select(prose_repo, [SKILL, "server/loregarden/services/leaf.py"])
    assert _names(selected) == {
        "test_skills.py",
        "test_reads_tree.py",
        "test_middle.py",
        "test_dynamic.py",
    }


@pytest.mark.parametrize(
    ("constant", "names_it"),
    [
        ("agent_context/agents/misc_agents/role_v1.md", True),
        ("agents/misc_agents/role_v1.md", True),
        ("misc_agents/role_v1.md", True),
        ("role_v1.md", True),
        ("isc_agents/role_v1.md", False),
        ("le_v1.md", False),
        ("other_v1.md", False),
    ],
)
def test_a_constant_names_a_prose_file_by_path_suffix_or_basename(constant, names_it):
    assert selector.names_context_file(frozenset([constant]), ROLE) is names_it


# --------------------------------------------------------------------------- #
# hook and repo scripts: named by path, module name or import, never the graph
# --------------------------------------------------------------------------- #


@pytest.fixture
def script_repo(fake_repo: Path) -> Path:
    """`run.sh` runs `gate.py`, which imports `helper`; tests name each a different way."""
    hooks = fake_repo / ".lefthook" / "scripts"
    hooks.mkdir(parents=True)
    (hooks / "run.sh").write_text('python3 .lefthook/scripts/gate.py "$@"\n', encoding="utf-8")
    (hooks / "gate.py").write_text("from helper import parse\n", encoding="utf-8")
    (hooks / "helper.py").write_text("def parse(): ...\n", encoding="utf-8")
    (hooks / "lonely.sh").write_text("echo hi\n", encoding="utf-8")
    (fake_repo / "scripts").mkdir()
    (fake_repo / "scripts" / "reload.sh").write_text("touch x\n", encoding="utf-8")
    (fake_repo / "scripts" / "unnamed.sh").write_text("echo\n", encoding="utf-8")
    pkg = fake_repo / "server" / "loregarden" / "services"
    (pkg / "runner.py").write_text('SCRIPT = "lonely.sh"\n', encoding="utf-8")

    tests = fake_repo / "server" / "tests"
    bodies = {
        "test_runs_hook.py": 'HOOK = ROOT / ".lefthook" / "scripts" / "run.sh"',
        "test_spec_gate.py": 'spec = spec_from_file_location("gate", PATH)',
        "test_imports_helper.py": "import helper",
        "test_reload.py": 'SCRIPT = "scripts/reload.sh"',
        "test_runner.py": "from loregarden.services import runner",
        "test_bystander.py": 'NAME = "something else.sh"',
    }
    for name, body in bodies.items():
        (tests / name).write_text(f"{body}\ndef test_t():\n    pass\n", encoding="utf-8")
    return fake_repo


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        # Named by its own path; nothing reaches it.
        ("scripts/reload.sh", {"test_reload.py"}),
        # By module name; and run.sh, which runs it, brings in test_runs_hook.
        (".lefthook/scripts/gate.py", {"test_spec_gate.py", "test_runs_hook.py"}),
        # Imported by gate.py, which run.sh runs: every way in is selected.
        (
            ".lefthook/scripts/helper.py",
            {"test_imports_helper.py", "test_spec_gate.py", "test_runs_hook.py"},
        ),
        # Named only by a package module: the tests importing that module.
        (".lefthook/scripts/lonely.sh", {"test_runner.py"}),
        # Named by nothing: zero, which the CLI turns into the full suite.
        ("scripts/unnamed.sh", set()),
    ],
)
def test_a_script_change_selects_the_tests_that_reach_it(
    script_repo: Path, changed: str, expected: set[str]
):
    assert _names(selector.select(script_repo, [changed])) == expected


def test_repo_markdown_selects_the_tests_naming_it_and_the_scripts_that_read_it(
    script_repo: Path,
):
    (script_repo / "CLAUDE.md").write_text("# rules\n", encoding="utf-8")
    (script_repo / ".lefthook" / "scripts" / "md_check.py").write_text(
        'ALLOWED = {"CLAUDE.md"}\n', encoding="utf-8"
    )
    tests = script_repo / "server" / "tests"
    (tests / "test_reads_rules.py").write_text(
        'RULES = ROOT / "CLAUDE.md"\ndef test_t():\n    pass\n', encoding="utf-8"
    )
    (tests / "test_md_check.py").write_text(
        'NAME = "md_check"\ndef test_t():\n    pass\n', encoding="utf-8"
    )

    assert _names(selector.select(script_repo, ["CLAUDE.md"])) == {
        "test_reads_rules.py",
        "test_md_check.py",
    }


def test_a_deleted_script_still_selects_what_named_it(script_repo: Path):
    (script_repo / ".lefthook" / "scripts" / "helper.py").unlink()

    selected = _names(selector.select(script_repo, [".lefthook/scripts/helper.py"]))

    assert "test_imports_helper.py" in selected


@pytest.mark.parametrize(
    ("names", "rel", "named"),
    [
        ({"sync-deps.sh"}, ".lefthook/scripts/sync-deps.sh", True),
        ({"scripts/sync-deps.sh"}, ".lefthook/scripts/sync-deps.sh", True),
        ({"py_organization_check"}, ".lefthook/scripts/py_organization_check.py", True),
        # A stem names a Python module only; `capture` is not `capture.sh`.
        ({"capture"}, ".lefthook/scripts/capture.sh", False),
        ({"sync-deps"}, ".lefthook/scripts/sync-deps.sh", False),
    ],
)
def test_a_name_reaches_a_script_by_path_basename_or_module(names, rel, named):
    assert selector.names_script(frozenset(names), rel) is named


def test_cli_narrows_a_hook_only_change(script_repo: Path):
    _git(script_repo, "init", "-q", ".")
    _git(script_repo, "config", "user.email", "t@example.com")
    _git(script_repo, "config", "user.name", "t")
    _git(script_repo, "add", "-A")
    _git(script_repo, "commit", "-qm", "base")
    (script_repo / "scripts" / "reload.sh").write_text("touch y\n", encoding="utf-8")
    _git(script_repo, "commit", "-aqm", "revise the reload script")

    result = _run_cli(script_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert result.stdout.split() == ["server/tests/test_reload.py"]


# --------------------------------------------------------------------------- #
# the CLI contract the hook depends on
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_SCRUBBED_ENV)


def _run_cli(repo: Path, base: str, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_SELECTOR), "--repo", str(repo), "--base", base, *extra],
        capture_output=True,
        text=True,
        env=_SCRUBBED_ENV,
    )


@pytest.fixture
def git_repo(fake_repo: Path) -> Path:
    _git(fake_repo, "init", "-q", ".")
    _git(fake_repo, "config", "user.email", "t@example.com")
    _git(fake_repo, "config", "user.name", "t")
    _git(fake_repo, "add", "-A")
    _git(fake_repo, "commit", "-qm", "base")
    return fake_repo


def test_cli_prints_repo_relative_paths(git_repo: Path):
    leaf = git_repo / "server" / "loregarden" / "services" / "leaf.py"
    leaf.write_text("VALUE = 2\n", encoding="utf-8")
    _git(git_repo, "commit", "-aqm", "change leaf")

    result = _run_cli(git_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_SELECTED
    assert result.stdout.split() == ["server/tests/test_dynamic.py", "server/tests/test_middle.py"]


def test_a_stage_runs_uncommitted_edits_are_seen_only_with_worktree(git_repo: Path):
    """A stage agent leaves its work in the tree for the orchestrator's commit.

    Without `--worktree` the selector diffs `base...HEAD`, so the stage's own
    edit is invisible and it reports no diff at all.
    """
    leaf = git_repo / "server" / "loregarden" / "services" / "leaf.py"
    leaf.write_text("VALUE = 2\n", encoding="utf-8")

    committed_only = _run_cli(git_repo, "HEAD")
    with_tree = _run_cli(git_repo, "HEAD", "--worktree")

    assert committed_only.stdout == ""
    assert with_tree.returncode == selector.EXIT_SELECTED, with_tree.stderr
    assert with_tree.stdout.split() == [
        "server/tests/test_dynamic.py",
        "server/tests/test_middle.py",
    ]


def test_cli_signals_full_suite_with_a_reason(git_repo: Path):
    (git_repo / ".gitignore").write_text("x: 1\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "touch repo config")

    result = _run_cli(git_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_RUN_EVERYTHING
    assert ".gitignore" in result.stderr


def test_a_full_run_still_names_what_the_mappable_changes_reach(git_repo: Path, tmp_path: Path):
    """`.gitignore` forces the full suite; the leaf change's tests go first in it."""
    (git_repo / ".gitignore").write_text("x: 1\n", encoding="utf-8")
    leaf = git_repo / "server" / "loregarden" / "services" / "leaf.py"
    leaf.write_text("VALUE = 2\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "touch repo config and leaf")
    out = tmp_path / "run-first.txt"

    result = _run_cli(git_repo, "HEAD~1", "--run-first-out", str(out))

    assert result.returncode == selector.EXIT_RUN_EVERYTHING, result.stderr
    assert ".gitignore" in result.stderr
    assert result.stdout == ""
    assert out.read_text(encoding="utf-8").split() == [
        "server/tests/test_dynamic.py",
        "server/tests/test_middle.py",
    ]


def test_run_first_puts_the_closest_tests_first(fake_repo: Path):
    """Changed tests, then direct importers, then transitive ones — not alphabetical.

    "Reaches" is most of the real suite for a widely imported module (691 of
    ~720 files for `git_subprocess.py`); in path order the broken test there
    ran 4546th of 14386, and closest-first moved it to 859th.
    """
    tests = fake_repo / "server" / "tests"
    (tests / "test_aaa_transitive.py").write_text(
        "from loregarden.services import middle\n\ndef test_a():\n    assert middle\n",
        encoding="utf-8",
    )
    (tests / "test_zzz_changed.py").write_text("def test_c():\n    pass\n", encoding="utf-8")

    order = selector.run_first(
        fake_repo,
        [".gitignore", "server/loregarden/services/leaf.py", "server/tests/test_zzz_changed.py"],
    )

    assert [path.name for path in order] == [
        "test_zzz_changed.py",
        "test_dynamic.py",
        "test_aaa_transitive.py",
        "test_middle.py",
    ]


def test_cli_keeps_the_nearest_when_asked(chain_repo: Path):
    _git(chain_repo, "init", "-q", ".")
    _git(chain_repo, "config", "user.email", "t@example.com")
    _git(chain_repo, "config", "user.name", "t")
    _git(chain_repo, "add", "-A")
    _git(chain_repo, "commit", "-qm", "base")
    (chain_repo / "server" / "loregarden" / "base.py").write_text("X = 1\n", encoding="utf-8")
    _git(chain_repo, "commit", "-aqm", "change base")

    nearest = _run_cli(chain_repo, "HEAD~1", "--nearest")
    whole = _run_cli(chain_repo, "HEAD~1")

    assert nearest.stdout.split() == ["server/tests/test_base.py", "server/tests/test_one.py"]
    assert len(whole.stdout.split()) == 4


def test_a_narrowed_run_names_its_selection_to_run_first(git_repo: Path, tmp_path: Path):
    leaf = git_repo / "server" / "loregarden" / "services" / "leaf.py"
    leaf.write_text("VALUE = 2\n", encoding="utf-8")
    _git(git_repo, "commit", "-aqm", "change leaf")
    out = tmp_path / "run-first.txt"

    result = _run_cli(git_repo, "HEAD~1", "--run-first-out", str(out))

    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert out.read_text(encoding="utf-8").split() == result.stdout.split()


def test_an_unmappable_only_diff_names_nothing_to_run_first(git_repo: Path, tmp_path: Path):
    (git_repo / ".gitignore").write_text("x: 1\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "touch repo config")
    out = tmp_path / "run-first.txt"

    result = _run_cli(git_repo, "HEAD~1", "--run-first-out", str(out))

    assert result.returncode == selector.EXIT_RUN_EVERYTHING
    assert out.read_text(encoding="utf-8") == ""


def test_cli_runs_everything_when_nothing_is_reachable(git_repo: Path):
    """Zero selected tests is more often a hole in the graph than a fact."""
    orphan = git_repo / "server" / "loregarden" / "services" / "orphan.py"
    orphan.write_text("X = 1\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "add orphan module")

    result = _run_cli(git_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_RUN_EVERYTHING
    assert "no test file reaches" in result.stderr


def test_cli_runs_everything_for_a_fixture_no_test_names(git_repo: Path):
    fixture = git_repo / "server" / "tests" / "fixtures" / "orphan.json"
    fixture.parent.mkdir()
    fixture.write_text("{}\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "add an unread fixture")

    result = _run_cli(git_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_RUN_EVERYTHING
    assert "no test file reaches" in result.stderr


def test_cli_runs_everything_on_an_empty_diff(git_repo: Path):
    result = _run_cli(git_repo, "HEAD")
    assert result.returncode == selector.EXIT_RUN_EVERYTHING


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("from loregarden.services.leaf import VALUE\n\x00\n", id="nul-byte"),
        pytest.param("from loregarden.services.leaf import VALUE\ndef (:\n", id="syntax-error"),
    ],
)
def test_cli_runs_everything_when_a_module_cannot_be_parsed(git_repo: Path, body: str):
    """An unparseable module is a hole in the graph, not a module importing nothing.

    test_middle reaches leaf only through middle. Recording middle as edgeless
    dropped test_middle from a leaf change while test_dynamic kept the run
    looking narrowed and green.
    """
    pkg = git_repo / "server" / "loregarden" / "services"
    (pkg / "middle.py").write_text(body, encoding="utf-8")
    (pkg / "leaf.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(git_repo, "commit", "-aqm", "break middle, change leaf")

    result = _run_cli(git_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_RUN_EVERYTHING, result.stdout
    assert "middle.py" in result.stderr, result.stderr
    assert result.stdout == "", result.stdout


# --------------------------------------------------------------------------- #
# --budget: a push never asks for the full suite
# --------------------------------------------------------------------------- #


def test_a_budget_keeps_the_closest_files(chain_repo: Path):
    _git(chain_repo, "init", "-q", ".")
    _git(chain_repo, "config", "user.email", "t@example.com")
    _git(chain_repo, "config", "user.name", "t")
    _git(chain_repo, "add", "-A")
    _git(chain_repo, "commit", "-qm", "base")
    (chain_repo / "server" / "loregarden" / "base.py").write_text("X = 1\n", encoding="utf-8")
    _git(chain_repo, "commit", "-aqm", "change base")

    result = _run_cli(chain_repo, "HEAD~1", "--budget", "3")

    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert result.stdout.split() == [
        "server/tests/test_base.py",
        "server/tests/test_one.py",
        "server/tests/test_two.py",
    ]
    assert "3 of 4" in result.stderr and "test_three.py" in result.stderr


def test_a_budget_wider_than_the_selection_changes_nothing(git_repo: Path):
    leaf = git_repo / "server" / "loregarden" / "services" / "leaf.py"
    leaf.write_text("VALUE = 2\n", encoding="utf-8")
    _git(git_repo, "commit", "-aqm", "change leaf")

    result = _run_cli(git_repo, "HEAD~1", "--budget", "40")

    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert result.stdout.split() == _run_cli(git_repo, "HEAD~1").stdout.split()
    assert result.stderr == ""


def test_threshold_document_change_is_pinned_before_the_budget():
    """AC1: a generated-block change cannot be truncated out of the push.

    Mutation killer: removing the structural pin, or applying it after slicing,
    leaves the threshold test at its old rank and lets a 40-file push miss it.
    """
    selected = [_ROOT / f"server/tests/test_near_{index}.py" for index in range(40)]
    selected.append(_ROOT / "server/tests/test_threshold_docs.py")

    kept = selector._budgeted(
        _ROOT,
        selected,
        40,
        None,
        ["server/loregarden/services/thresholds/registry.py"],
    )

    assert kept[0].relative_to(_ROOT).as_posix() == "server/tests/test_threshold_docs.py"
    assert len(kept) == 40
    assert sum(path.name == "test_threshold_docs.py" for path in kept) == 1


@pytest.mark.parametrize(
    "changed_path",
    [
        "server/loregarden/services/thresholds/registry.py",
        "server/loregarden/services/thresholds/render.py",
        "scripts/generate_threshold_docs.py",
        "docs/thresholds.md",
    ],
)
def test_each_threshold_block_source_triggers_the_same_pin(changed_path):
    """AC2: registry, renderer, generator, and generated source paths share one rule.

    Mutation killer: protecting only the registry or only the generator leaves
    one SOURCE_DOCS route able to bypass the test.
    """
    selected = [_ROOT / "server/tests/test_other.py", _ROOT / "server/tests/test_threshold_docs.py"]

    kept = selector._budgeted(_ROOT, selected, 1, None, [changed_path])

    assert [path.name for path in kept] == ["test_threshold_docs.py"]


@pytest.mark.parametrize(
    "changed_path",
    [
        "AGENTS.md",
        "CLAUDE.md",
        "agent_context/agents/common_assets/test_selection_v1.md",
        "agent_context/agents/common_assets/ux_surfaces_v1.md",
        "agent_context/agents/common_assets/motion_v1.md",
    ],
)
def test_each_source_doc_with_a_managed_block_triggers_the_pin(changed_path):
    """Every SOURCE_DOCS row carrying a managed block must reach its test."""
    selected = [_ROOT / "server/tests/test_other.py", _ROOT / "server/tests/test_threshold_docs.py"]

    kept = selector._budgeted(_ROOT, selected, 1, None, [changed_path])

    assert [path.name for path in kept] == ["test_threshold_docs.py"]


def test_an_unmappable_path_runs_what_the_rest_of_the_diff_reaches(git_repo: Path):
    (git_repo / ".gitignore").write_text("x: 1\n", encoding="utf-8")
    leaf = git_repo / "server" / "loregarden" / "services" / "leaf.py"
    leaf.write_text("VALUE = 2\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "touch repo config and leaf")

    result = _run_cli(git_repo, "HEAD~1", "--budget", "1")

    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert result.stdout.split() == ["server/tests/test_dynamic.py"]
    assert ".gitignore" in result.stderr


def _commit_unmappable(repo: Path) -> str:
    (repo / ".gitignore").write_text("x: 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "touch repo config")
    return "HEAD~1"


def _commit_orphan(repo: Path) -> str:
    (repo / "server" / "loregarden" / "services" / "orphan.py").write_text("X = 1\n", "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "add orphan module")
    return "HEAD~1"


def _commit_unparseable(repo: Path) -> str:
    pkg = repo / "server" / "loregarden" / "services"
    (pkg / "middle.py").write_text("from loregarden.services.leaf import VALUE\ndef (:\n", "utf-8")
    (pkg / "leaf.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(repo, "commit", "-aqm", "break middle, change leaf")
    return "HEAD~1"


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (_commit_unmappable, ".gitignore"),
        (_commit_orphan, "no test file reaches"),
        (lambda repo: "HEAD", "no diff against HEAD"),
        (_commit_unparseable, "middle.py"),
    ],
    ids=["unmappable", "nothing-reachable", "empty-diff", "unparseable"],
)
def test_a_budget_samples_the_suite_where_it_would_have_run_everything(git_repo, change, why):
    for extra in range(3):
        (git_repo / "server" / "tests" / f"test_extra_{extra}.py").write_text(
            "def test_e():\n    pass\n", encoding="utf-8"
        )
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-qm", "more tests")
    base = change(git_repo)

    result = _run_cli(git_repo, base, "--budget", "2")

    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert result.stdout.split() == [
        "server/tests/test_dynamic.py",
        "server/tests/test_extra_2.py",
    ]
    assert why in result.stderr
    assert "sample of 2 of 6" in result.stderr


def test_the_spread_is_even_deterministic_and_starts_at_the_first():
    tests = [Path(f"test_{n:02d}.py") for n in range(10)]
    picked = selector.spread(list(reversed(tests)), 3)
    assert picked == [tests[0], tests[3], tests[6]]
    assert selector.spread(tests, 3) == picked
    assert selector.spread(tests, 10) == tests
    assert selector.spread(tests, 25) == tests
    assert selector.spread(tests, 1) == [tests[0]]


@pytest.mark.parametrize("budget", ["0", "-1", "x"])
def test_a_budget_must_be_a_positive_integer(git_repo: Path, budget: str):
    result = _run_cli(git_repo, "HEAD", "--budget", budget)
    assert result.returncode == 2
    assert "--budget" in result.stderr and "unrecognized" not in result.stderr
    assert result.stdout == ""


def test_cli_narrows_a_change_to_agent_prose(prose_repo: Path):
    _git(prose_repo, "init", "-q", ".")
    _git(prose_repo, "config", "user.email", "t@example.com")
    _git(prose_repo, "config", "user.name", "t")
    _git(prose_repo, "add", "-A")
    _git(prose_repo, "commit", "-qm", "base")
    (prose_repo / ROLE).write_text("# prose, revised\n", encoding="utf-8")
    _git(prose_repo, "commit", "-aqm", "revise the role")

    result = _run_cli(prose_repo, "HEAD~1")
    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert result.stdout.split() == [
        "server/tests/test_names_role.py",
        "server/tests/test_reads_tree.py",
        "server/tests/test_roles.py",
    ]


# --------------------------------------------------------------------------- #
# the hook wiring
# --------------------------------------------------------------------------- #


def test_server_hook_falls_back_to_the_full_suite():
    """Every path out of selection must reach a real pytest run.

    The worker count used to be the literal `-n auto`, and this asserted that
    string twice. It is now `-n "$TEST_WORKERS"`, a budget shared with the client
    runner: `auto` takes one worker per core, which on a box that also serves the
    MCP gateway produced load average 158 and a control plane that stopped
    answering. The intent asserted here is unchanged — both paths out of
    selection invoke pytest for real — and the *absence* of `-n auto` is pinned
    in test_prepush_worker_budget, which owns the budget itself.

    Matched on the invocation's stable tail rather than on the whole command.
    This assertion has now broken twice for a reason it does not care about: once
    when the worker count changed, and once when `-x` was added in front of `-q`.
    Both times the property it names — every path out of selection reaches a real
    pytest run — was still true. `-n "$TEST_WORKERS" --basetemp=` identifies the
    two real call sites exactly (the echo lines interpolate the variable
    unquoted), and survives a flag being added ahead of it.
    """
    script = (_ROOT / ".lefthook" / "scripts" / "server-tests.sh").read_text(encoding="utf-8")
    assert "select_pytest_targets.py" in script
    # Not a bare `python3`: a 3.9 on PATH cannot parse a module using `match`.
    assert 'server_python.sh" "$ROOT/.lefthook/scripts/select_pytest_targets.py"' in script
    assert "LOREGARDEN_FULL_TESTS" in script
    assert "-n auto" not in script, "a worker per core is what the budget replaced"
    # Two invocation sites: the full-suite fallback and the narrowed run.
    assert script.count('-n "$TEST_WORKERS" --basetemp=') >= 2


def test_both_pre_push_runners_stop_at_the_first_failure():
    """Fail fast, on purpose.

    The first failure is the only one worth reading: a cascade dominates the
    output and picks the wrong suspect — one recorded run here showed 54 "unable
    to find an element" errors downstream of 4 real timeouts. It also bounds what
    a broken push costs, which is not academic on this box: the full-suite
    fallback ran 1:40 under load, and the push that added these flags came back
    in 7:23 because `-x` stopped it.

    Pinned because removing a flag for "one full local run" is a one-character
    diff that reads as harmless, and nothing else would notice. CI runs to
    completion without either flag, so the total count is never lost.
    """
    scripts = _ROOT / ".lefthook" / "scripts"
    server = (scripts / "server-tests.sh").read_text(encoding="utf-8")
    client = (scripts / "client-tests.sh").read_text(encoding="utf-8")

    # The invocation lines, not the whole file. The first version of this
    # counted "pytest -x " across the script and was satisfied by the two `echo`
    # lines that merely print the command — it passed with `-x` stripped from a
    # real call site, which a mutation check caught and nothing else would have.
    pytest_calls = [
        line.strip() for line in server.splitlines() if line.strip().startswith("pytest ")
    ]
    assert len(pytest_calls) >= 2, f"expected both invocation sites, found {pytest_calls}"
    for call in pytest_calls:
        assert call.startswith("pytest -x "), f"call site is no longer fail-fast: {call}"
        # `-x` stops at a failure only once the run reaches it: last push's
        # failures go first, so the re-push after a fix answers in seconds.
        assert " --ff " in call, f"call site no longer runs last failures first: {call}"
        # Without it xdist hands worker 1 the whole front of the collection.
        assert " --maxschedchunk=1 " in call, f"call site no longer runs in order: {call}"
    # A full run starts with what the change reaches (pytest_run_first.py).
    assert '-p pytest_run_first --run-first="$RUN_FIRST"' in server

    for line in client.splitlines():
        stripped = line.strip()
        if stripped.startswith('"${TEST_NICE[@]}" npm test'):
            assert "--bail" in stripped, f"jest run does not stop at the first failure: {stripped}"


def test_server_hook_gives_pytest_a_private_temp_root():
    """Both pytest invocations must name their own basetemp.

    pytest garbage-collects the older `pytest-of-<user>/pytest-N` roots it finds
    at session start, so two concurrent runs delete each other's trees and the
    loser dies in `pytest_sessionfinish` — reporting every test passed and then
    exiting non-zero. A push rejected that way looks like a flaky suite and is
    not one, which is why this is pinned rather than left to a comment.
    """
    script = (_ROOT / ".lefthook" / "scripts" / "server-tests.sh").read_text(encoding="utf-8")
    assert "mktemp -d" in script
    # Every real run, not just the fallback one. Counted against the pytest
    # invocation itself rather than the prefix in front of it: the prefix gained
    # `"${TEST_NICE[@]}"` when the worker budget landed, and a literal that long
    # pins the command's spelling instead of the property being asserted.
    # Per invocation line, not by comparing counts of two long literals. That
    # comparison broke when `-x` was added ahead of `-q` — one side went to zero
    # and the assertion read `2 == 0`, which says nothing about basetemps. The
    # property is that no pytest call can be started without its own temp root,
    # and asking each call line directly is what actually states it.
    pytest_calls = [
        line.strip() for line in script.splitlines() if line.strip().startswith("pytest ")
    ]
    assert len(pytest_calls) >= 2, f"expected both invocation sites, found {pytest_calls}"
    for call in pytest_calls:
        assert '--basetemp="$BASETEMP"' in call, f"pytest call without its own temp root: {call}"
    # Cleanup that cannot itself fail the push.
    # The EXIT trap also prints the step summary, so it is matched by what it
    # must do — remove the root, and never fail the push doing it — not by its
    # whole spelling.
    (trap,) = [line for line in script.splitlines() if line.startswith("trap ")]
    assert trap.endswith("' EXIT")
    # The root is $RUN_TEMP, not $BASETEMP: pytest rmtree's a basetemp it is
    # handed, so the test-count file lives beside it, and removing the parent is
    # what removes both.
    assert 'BASETEMP="$RUN_TEMP/pytest"' in script
    # The removal moved into `release_pytest_temp_root`, which the trap calls, so
    # the trap can name the path and the bytes it could not remove instead of
    # swallowing the failure (lg-carry-product-3354 AC1). The property is the
    # same: the trap reaches a removal of $RUN_TEMP, and that removal cannot fail
    # the push. So it is read through the function rather than off the trap line.
    assert "release_pytest_temp_root" in trap
    body = script.split("release_pytest_temp_root() {", 1)[1].split("\n}", 1)[0]
    assert 'rm -rf "$RUN_TEMP"' in body, "the trap still removes the root"
    for line in body.splitlines():
        if 'rm -rf "$RUN_TEMP"' not in line:
            continue
        assert line.strip().startswith("if "), (
            f"the removal must not be able to fail the push, and this one can: {line.strip()}"
        )


def test_client_hook_narrows_jest_and_keeps_the_wide_checks():
    script = (_ROOT / ".lefthook" / "scripts" / "client-tests.sh").read_text(encoding="utf-8")
    assert "--changedSince=" in script
    assert "LOREGARDEN_FULL_TESTS" in script
    # oxlint and tsc still cover everything.
    assert "npm run lint" in script
    assert "npx tsc -b" in script


def test_naming_an_init_file_names_no_package_in_particular(hub_repo: Path):
    (hub_repo / "server" / "tests" / "test_about.py").write_text(
        'SOURCE = "__init__.py"\n', encoding="utf-8"
    )
    selected = _selected(hub_repo, "hub/__init__")
    assert "test_whole.py" in selected
    assert "test_about.py" not in selected


# --------------------------------------------------------------------------- #
# C5 (lg-carry-product-831) — a server-only push must not need `npm ci`
#
# This is where the ticket's own failure lives. A push from a worktree that had
# never run `npm ci` queued 1h26m, ran pytest, and failed in
# test_gate_scope_visibility.py, which drives the real `.cjs` gates and so
# imports `require_client_modules` from tests/toolchain.py. The diff reached
# neither `client/**` nor a `.cjs` gate script, so nothing about that push
# needed the client toolchain — the selection did.
#
# Both halves are asserted. Excluding the client-dependent modules
# unconditionally would make a server-only push green and leave the `.cjs` gates
# untested locally for the changes that actually reach them, so the exclusion is
# conditional on reach and the conditional half has its own tests.
# --------------------------------------------------------------------------- #

NEEDS_CLIENT_TEST = "test_needs_client.py"
GATE_CJS = ".lefthook/scripts/ts_organization_check.cjs"


@pytest.fixture
def toolchain_repo(fake_repo: Path) -> Path:
    """`fake_repo` plus a test that cannot run without client/node_modules.

    Shaped like the real one: the helper names the client tree by path, and the
    test both imports the helper and drives a `.cjs` gate by name.
    """
    tests = fake_repo / "server" / "tests"
    (tests / "toolchain.py").write_text(
        "from pathlib import Path\n\n"
        'CLIENT_MODULES = Path(__file__).parents[2] / "client" / "node_modules"\n'
        'NPM_CI = "run `npm ci` in client/"\n\n'
        "def require_client_modules() -> None:\n    assert CLIENT_MODULES\n",
        encoding="utf-8",
    )
    (tests / NEEDS_CLIENT_TEST).write_text(
        "from loregarden.services import middle\n"
        "from tests.toolchain import require_client_modules\n\n"
        # Shaped like test_gate_scope_visibility.py: it names the client tree
        # itself (the gate is run over a .ts file) as well as the gate script.
        'TS_FILE = "client/src/new_mod.ts"\n\n'
        "def test_gate():\n"
        "    require_client_modules()\n"
        '    assert middle and TS_FILE and "ts_organization_check.cjs"\n',
        encoding="utf-8",
    )
    # A second one, named nothing like the first: the exclusion must follow the
    # two helper names push-prerequisites.sh greps for, never a filename list.
    (tests / "test_zzz_other_gate.py").write_text(
        "from loregarden.services import middle\n"
        "from tests.toolchain import NPM_CI\n\n"
        "def test_other():\n    assert middle and NPM_CI\n",
        encoding="utf-8",
    )
    gate = fake_repo / ".lefthook" / "scripts"
    gate.mkdir(parents=True)
    (gate / "ts_organization_check.cjs").write_text("// a gate\n", encoding="utf-8")
    return fake_repo


def test_a_server_only_change_does_not_select_a_test_that_needs_the_client(toolchain_repo: Path):
    """C5a. The title's failure: the diff reaches no client file and no .cjs gate."""
    selected = _names(selector.select(toolchain_repo, ["server/loregarden/services/leaf.py"]))

    assert NEEDS_CLIENT_TEST not in selected, selected
    assert "test_zzz_other_gate.py" not in selected, selected


def test_the_server_only_change_still_selects_everything_else_it_reaches(
    toolchain_repo: Path,
):
    """C5a. Excluding one module must not quietly narrow the rest of the run."""
    selected = _names(selector.select(toolchain_repo, ["server/loregarden/services/leaf.py"]))

    assert {"test_middle.py", "test_dynamic.py"} <= selected, selected


@pytest.mark.parametrize("changed", ["client/src/App.tsx", GATE_CJS])
def test_a_change_that_reaches_the_client_or_a_gate_still_selects_it(
    toolchain_repo: Path, changed: str
):
    """C5b. The conditional half. Unconditional exclusion would pass C5a alone.

    `client/src/App.tsx` reaches the client tree; the `.cjs` gate is the script
    the test drives. Either way the push genuinely needs `npm ci`, and
    push-prerequisites.sh must still say so before anything queues.
    """
    selected = _names(selector.select(toolchain_repo, [changed]))

    assert NEEDS_CLIENT_TEST in selected, selected


def test_a_mixed_change_keeps_the_client_dependent_test(toolchain_repo: Path):
    """C5b. A diff reaching both must not be decided by its server half."""
    selected = _names(
        selector.select(
            toolchain_repo, ["server/loregarden/services/leaf.py", "client/src/App.tsx"]
        )
    )

    assert NEEDS_CLIENT_TEST in selected, selected
    assert "test_middle.py" in selected, selected


def test_a_change_to_the_client_dependent_test_itself_still_runs_it(toolchain_repo: Path):
    """C5. A changed test always runs itself; the exclusion must not eat that.

    Otherwise editing the gate test is the one change that never runs it.
    """
    selected = _names(selector.select(toolchain_repo, [f"server/tests/{NEEDS_CLIENT_TEST}"]))

    assert NEEDS_CLIENT_TEST in selected, selected


def test_the_sample_a_push_falls_back_to_leaves_the_client_out(toolchain_repo: Path):
    """C5a. The arm the 2026-11-23 push actually took.

    A diff the selector cannot map runs an even sample under `--budget`, not the
    full suite (push-base.sh). If the sample can contain a client-dependent
    module, a server-only push from a client-less checkout still asks for
    `npm ci` — which is the original failure with an extra step.
    """
    _git(toolchain_repo, "init", "-q", ".")
    _git(toolchain_repo, "config", "user.email", "t@example.com")
    _git(toolchain_repo, "config", "user.name", "t")
    _git(toolchain_repo, "add", "-A")
    _git(toolchain_repo, "commit", "-qm", "base")
    (toolchain_repo / "server" / "pyproject.toml").write_text("[tool.x]\n", encoding="utf-8")
    _git(toolchain_repo, "add", "-A")
    _git(toolchain_repo, "commit", "-qm", "unmappable")

    result = _run_cli(toolchain_repo, "HEAD~1", "--nearest", "--budget", "40")

    assert result.returncode == selector.EXIT_SELECTED, result.stderr
    assert f"server/tests/{NEEDS_CLIENT_TEST}" not in result.stdout.split(), result.stdout
    assert result.stdout.split(), "the sample must still name something to run"


# --------------------------------------------------------------------------- #
# C12 (lg-carry-product-831, amended from finding lg-carry-product-3301) —
# `needs_client_modules` answers on a real dependency, not on a substring
#
# C5's exclusion is only as honest as the predicate behind it. At the commit
# this ticket's spec was amended, `needs_client_modules` was
# `any(name in text for name in CLIENT_TOOLCHAIN_NAMES)` over the whole file,
# so it answered True for the two modules that merely *write* those names into
# fixture text — this module and `test_push_prerequisites.py` — and a push that
# changed the selector or the hook therefore never ran either module's own
# tests. The predicate that separates the three files is a real dependency on
# `tests.toolchain`: `test_gate_scope_visibility.py` imports it, the other two
# only quote it.
#
# A substring scan and a filename list both satisfy C12a's three named files by
# accident, so the cases below are mostly mutation killers: a module that names
# the predicate's own helpers in a string, one that imports a module whose name
# merely *starts* with `tests.toolchain`, and an assertion that no test module
# is named in the selector's code.
# --------------------------------------------------------------------------- #

#: The three real modules C12a names, and the answer each must get. The two
#: False ones write `from tests.toolchain import …` into fixture strings;
#: `test_gate_scope_visibility.py:43` really executes the import.
C12_REAL_MODULES = {
    "test_pytest_target_selection.py": False,
    "test_push_prerequisites.py": False,
    "test_gate_scope_visibility.py": True,
}


@pytest.mark.parametrize(("module", "expected"), sorted(C12_REAL_MODULES.items()))
def test_needs_client_modules_answers_on_a_real_import_not_on_quoted_text(module, expected):
    """C12a. The three files the criterion names, read from the real tree."""
    answer = selector.needs_client_modules(_ROOT / "server" / "tests" / module)

    assert answer is expected, f"{module}: needs_client_modules said {answer}"


def _probe(tmp_path: Path, source: str) -> bool:
    probe = tmp_path / "test_probe.py"
    probe.write_text(source, encoding="utf-8")
    return selector.needs_client_modules(probe)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("from tests.toolchain import require_client_modules\n", id="from-import"),
        pytest.param("from tests.toolchain import NPM_CI\n", id="from-import-constant"),
        pytest.param("import tests.toolchain\n", id="plain-import"),
        pytest.param("from tests import toolchain\n", id="import-the-module-itself"),
        pytest.param("from tests.toolchain import require_client_modules as need\n", id="aliased"),
        pytest.param(
            "def test_x():\n    from tests.toolchain import NPM_CI\n\n    assert NPM_CI\n",
            id="imported-inside-the-test-body",
        ),
    ],
)
def test_every_real_dependency_on_the_toolchain_is_recognised(tmp_path: Path, source: str):
    """C12a. A dependency is a dependency however it is spelled.

    An implementation that only recognises `from tests.toolchain import X` would
    pass the three named files and silently run a module that needs the client.
    """
    assert _probe(tmp_path, source) is True


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "# writes a fixture module for the selector under test\n"
            'FIXTURE = "from tests.toolchain import require_client_modules\\n"\n',
            id="the-shape-that-made-this-criterion-exist",
        ),
        pytest.param(
            'SOURCE = "require_client_modules"\nOTHER = "NPM_CI"\n',
            id="the-two-helper-names-as-bare-strings",
        ),
        pytest.param(
            '"""Mentions tests.toolchain and require_client_modules in prose."""\n',
            id="docstring-prose",
        ),
        pytest.param("# from tests.toolchain import NPM_CI\n", id="a-commented-out-import"),
        pytest.param(
            "from tests.toolchain_helpers import something\n",
            id="a-module-whose-name-merely-starts-with-the-predicates",
        ),
        pytest.param(
            "from other.toolchain import require_client_modules\n",
            id="some-other-projects-toolchain",
        ),
        pytest.param("from tests.repo_paths import REPO_ROOT\n", id="an-ordinary-helper"),
    ],
)
def test_naming_the_toolchain_without_depending_on_it_is_not_a_dependency(
    tmp_path: Path, source: str
):
    """C12a. Each of these is a mutation that a substring scan gets wrong."""
    assert _probe(tmp_path, source) is False


def test_a_module_that_does_not_parse_is_answered_rather_than_raised(tmp_path: Path):
    """C12a, failure state. The selector runs in a pre-push hook over whatever is
    on disk, including a half-written module. A crash there refuses the push with
    a traceback instead of an answer, which is the opposite of this ticket."""
    answer = _probe(tmp_path, "def test_x(:\n    from tests.toolchain import NPM_CI\n")

    assert answer in (True, False)


def test_a_module_that_is_not_utf8_is_answered_rather_than_raised(tmp_path: Path):
    """C12a, failure state. `errors="replace"` covered this before; an AST-based
    predicate has to keep covering it."""
    probe = tmp_path / "test_bytes.py"
    probe.write_bytes(b'X = "\xff\xfe"\nfrom tests.toolchain import NPM_CI\n')

    assert selector.needs_client_modules(probe) is True


def test_the_answer_is_the_same_every_time(tmp_path: Path):
    """C12a, determinism. A push that selects a different set on a re-run after a
    fix is a selector nobody can reason about."""
    source = "from tests.toolchain import NPM_CI\n"

    assert _probe(tmp_path, source) is _probe(tmp_path, source) is True


def test_the_selector_names_no_test_module_of_its_own(tmp_path: Path):
    """C12c. A filename list satisfies C12a's three named files and nothing else.

    Mirrors `test_push_prerequisites.py::test_the_check_names_no_test_module_of_its_own`
    for the other half of the pair. Docstrings are excluded — the module's prose
    cites `test_gate_scope_visibility.py` as the incident's evidence, which is
    not a predicate; a literal in *code* is.
    """
    tree = ast.parse(_SELECTOR.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    named = [
        found
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        for found in re.findall(r"\btest_[A-Za-z0-9_]+\.py", node.value)
    ]

    assert named == [], named


@pytest.fixture(scope="module")
def _real_repo_selection(package_trees) -> dict[str, set[str]]:
    """What a push touching one path of this repository selects.

    Module-scoped: each call walks this repository's whole import graph (~7s).
    Every test that needs a real-repo selection reads it from here — one that
    called `selector.select(_ROOT, ...)` in its own body paid the walk again,
    charged to its function-scoped setup, and broke the per-test ceiling at
    13.99s in CI run 49454627080.
    """
    del package_trees  # requested so the walk reuses the session's parsed package
    with trees_reused_by(selector):
        return {
            path: _names(selector.select(_ROOT, [path]))
            for path in (
                "lefthook.yml",
                ".lefthook/scripts/select_pytest_targets.py",
                ".lefthook/scripts/push-prerequisites.sh",
                ".lefthook/scripts/ts_organization_check.cjs",
            )
        }


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (".lefthook/scripts/select_pytest_targets.py", "test_pytest_target_selection.py"),
        (".lefthook/scripts/push-prerequisites.sh", "test_push_prerequisites.py"),
    ],
)
def test_a_push_that_changes_one_of_the_pair_runs_that_ones_tests(
    _real_repo_selection, changed: str, expected: str
):
    """C12b. The cost of the substring predicate, stated as behaviour: neither
    half of the "does this push need npm ci" pair had its own tests run by the
    push that changed it, because both modules quote the helper names."""
    assert expected in _real_repo_selection[changed], sorted(_real_repo_selection[changed])


def test_a_diff_that_reaches_a_gate_script_still_selects_the_client_dependent_tests(
    _real_repo_selection,
):
    """C12, with C5b restated: narrowing the predicate must not narrow the reach.

    `test_gate_scope_visibility.py` drives the real `.cjs` gates, so a diff that
    reaches one still selects it and the push still asks for `npm ci`.
    """
    selected = _real_repo_selection[".lefthook/scripts/ts_organization_check.cjs"]

    assert "test_gate_scope_visibility.py" in selected, sorted(selected)
