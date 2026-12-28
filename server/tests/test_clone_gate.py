"""The gate that refuses a Python change adding code that already exists.

Pins what it decides from a clone report (a side in a touched line fails, one
outside passes, a waiver needs a real reason, migrations and tests are not
graded), that jscpd's report is read as jscpd writes it, and, end to end on a
real repository of each layout a workspace uses, with loregarden's pinned
jscpd, that a pasted copy fails and its original alone passes.
"""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT
from tests.toolchain import require_client_modules, require_commands
from tests.worktree_helpers import git, make_repo

_SCRIPTS = REPO_ROOT / ".lefthook" / "scripts"
_CHECKER_PATH = _SCRIPTS / "py_clone_check.py"


def _load_checker():
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location("py_clone_check", _CHECKER_PATH)
    module = importlib.util.module_from_spec(spec)
    # Registered first: its dataclasses resolve their annotations through it.
    sys.modules["py_clone_check"] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()

import gate_entry  # noqa: E402 - loaded beside the checker, on its sys.path

A = "server/loregarden/a.py"
B = "server/loregarden/b.py"


def _clone(a_span=(10, 20), b_span=(30, 40)):
    return checker.Clone(11, checker.Side(A, *a_span), checker.Side(B, *b_span))


def _text(lines: dict[int, str] | None = None, length: int = 50) -> str:
    rows = ["x = 1"] * length
    for number, line in (lines or {}).items():
        rows[number - 1] = line
    return "\n".join(rows) + "\n"


def test_a_clone_with_a_side_in_a_touched_line_fails_naming_the_other_side():
    found = checker.findings([_clone()], {A: {15}}, lambda _: _text())

    assert found == [f"   {A}:10-20: 11 lines also at {B}:30-40"]


def test_a_clone_whose_changed_file_was_touched_elsewhere_passes():
    # The copy predates the change: not this change's to fix.
    assert checker.findings([_clone()], {A: {5, 45}}, lambda _: _text()) == []


def test_a_clone_between_two_files_the_change_never_touched_passes():
    assert checker.findings([_clone()], {"server/loregarden/c.py": None}, lambda _: _text()) == []


def test_a_whole_file_in_scope_counts_every_line_as_touched():
    # An untracked file, or one git would not diff: graded whole.
    assert len(checker.findings([_clone()], {B: None}, lambda _: _text())) == 1


def test_a_clone_touched_on_both_sides_is_reported_once():
    assert len(checker.findings([_clone()], {A: {12}, B: {33}}, lambda _: _text())) == 1


def test_a_waiver_with_a_reason_passes_and_one_without_fails():
    reason = "# py-clone: allow - the two settle different tables on purpose"
    above = _text({9: reason})
    thin = _text({9: "# py-clone: allow - short"})

    assert checker.findings([_clone()], {A: {15}}, lambda _: above) == []
    assert "no real reason" in checker.findings([_clone()], {A: {15}}, lambda _: thin)[0]


@pytest.mark.parametrize(
    ("path", "graded"),
    [
        ("server/loregarden/services/x.py", True),
        ("server/loregarden/db/migrations_ux_lanes.py", False),
        ("server/loregarden/db/migrations.py", False),
        ("server/loregarden/db/versions/person_judged_criteria.py", False),
        ("server/loregarden/db/migration_utils.py", True),
        ("server/tests/test_x.py", False),
        (".lefthook/scripts/py_one_home_check.py", True),
        ("src/shop/orders.py", True),
        ("src/shop/migrations/0001_initial.py", False),
        ("src/shop/tests/helpers.py", False),
        ("src/shop/orders_test.py", False),
        ("conftest.py", False),
    ],
)
def test_source_is_graded_and_migrations_and_tests_are_not(path, graded):
    assert checker._graded(REPO_ROOT / path, REPO_ROOT) is graded


def test_the_report_is_read_as_jscpd_writes_it():
    report = {
        "duplicates": [
            {
                "lines": 12,
                "firstFile": {"name": A, "start": 3, "end": 14},
                "secondFile": {"name": B, "start": 40, "end": 51},
            }
        ]
    }

    assert checker.parse_report(report) == [
        checker.Clone(12, checker.Side(A, 3, 14), checker.Side(B, 40, 51))
    ]


def test_imports_are_blanked_and_every_other_line_keeps_its_number():
    """Two modules importing the same names share no logic; a clone found
    after blanking still names the original file's lines."""
    source = "import os\nfrom a.b import (\n    c,\n    d,\n)\n\nx = os.sep\n"

    blanked = checker.without_imports(source)

    assert blanked.splitlines() == ["", "", "", "", "", "", "x = os.sep"]


def test_a_file_that_does_not_parse_is_scanned_as_written():
    assert checker.without_imports("import os\ndef (:\n") == "import os\ndef (:\n"


def test_without_jscpd_the_gate_cannot_run_and_says_so(tmp_path):
    scripts = tmp_path / ".lefthook" / "scripts"
    scripts.mkdir(parents=True)
    with pytest.raises(checker.JscpdUnavailable, match="npm ci"):
        checker.jscpd_binary(scripts)


_ORIGINAL = """def settle(session, blocks, wanted, kind, decision):
    settled = 0
    for block in blocks:
        if block.ticket.id not in wanted:
            continue
        block.ticket.block_kind = kind
        session.add(block.ticket)
        record_decision(session, block.ticket, decision=decision, stage_key=block.stage_key)
        settled += 1
    session.commit()
    return settled
"""


#: Where a workspace keeps its Python: loregarden nests it under server/, others
#: under src/ or at a project root no convention predicts.
_LAYOUTS = ("server/loregarden", "src/shop", "tools/shop")


@pytest.fixture(name="package_repo", params=_LAYOUTS)
def package_repo_fixture(tmp_path: Path, request) -> tuple[Path, str]:
    """A repository holding one function, with no node toolchain of its own."""
    require_client_modules()
    require_commands("node")
    repo = make_repo(tmp_path)
    package = repo / request.param
    package.mkdir(parents=True)
    if request.param.startswith("tools/"):
        (package.parent / "pyproject.toml").write_text("[project]\nname = 'shop'\n")
    (package / "__init__.py").write_text("")
    (package / "first.py").write_text(_ORIGINAL)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "the original")
    return repo, request.param


def _gate(repo: Path, checker_path: Path = _CHECKER_PATH) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(checker_path), "--repo", str(repo), "--scope", "worktree"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_pasted_copy_fails_the_gate_and_the_original_alone_passes(package_repo):
    repo, package = package_repo
    alone = _gate(repo)
    (repo / package / "second.py").write_text(
        "def other():\n    return 1\n\n\n" + _ORIGINAL.replace("settle(", "settle_again(")
    )
    pasted = _gate(repo)

    assert alone.returncode == 0, alone.stdout + alone.stderr
    assert pasted.returncode == 1, pasted.stdout + pasted.stderr
    assert f"{package}/second.py" in pasted.stdout
    assert f"{package}/first.py" in pasted.stdout


def test_a_repos_own_jscpd_config_does_not_loosen_the_gate(package_repo):
    """blobert's `jscpd.json` sets 10 lines; a workspace's config is its own
    business, not this gate's thresholds."""
    repo, package = package_repo
    (repo / ".jscpd.json").write_text('{"minLines": 50, "minTokens": 500, "ignore": ["**/*.py"]}')
    (repo / package / "second.py").write_text(_ORIGINAL.replace("settle(", "settle_again("))

    done = _gate(repo)

    assert done.returncode == 1, done.stdout + done.stderr


def test_a_change_too_short_to_hold_a_clone_passes(tmp_path):
    """jscpd writes no report when no file reaches --min-lines; that is clean
    only because the changed file is checked to be that short."""
    require_client_modules()
    require_commands("node")
    repo = make_repo(tmp_path)
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "base.py").write_text("x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    (repo / "src" / "pkg" / "base.py").write_text("x = 1\ny = 2\n")

    done = _gate(repo)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "examined 1 file(s)" in done.stdout, done.stdout


def test_a_gate_whose_jscpd_is_missing_exits_unavailable_not_clean(package_repo, tmp_path):
    """A loregarden checkout with no client toolchain: copied, so the real one is untouched."""
    repo, package = package_repo
    scripts = tmp_path / "bare-loregarden" / ".lefthook" / "scripts"
    shutil.copytree(_SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (repo / package / "second.py").write_text("x = 1\n")

    done = _gate(repo, scripts / _CHECKER_PATH.name)

    assert done.returncode == gate_entry.EX_UNAVAILABLE, done.stdout + done.stderr
    assert "npm ci" in done.stdout


@pytest.mark.slow(
    reason="it is one jscpd scan of the whole server/ source root, about 12 s; "
    "a copy that reached main can sit in any file, so a sample would miss it"
)
def test_the_package_today_has_no_copies_left_but_waived_ones():
    """The clones the scan found when the gate landed were folded into one home.

    A new copy fails the commit that adds it; this catches one that reached
    main some other way (a gate skipped, a merge of two clean halves). A clone
    may stay only with a waiver on one of its sides.
    """
    require_client_modules()
    require_commands("node")

    def waived(side) -> bool:
        lines = (REPO_ROOT / side.path).read_text(encoding="utf-8").splitlines()
        reason = checker._waiver(lines, side.start, side.end)
        return reason is not None and len(reason) >= checker._MIN_WAIVER_REASON_CHARS

    found = checker.scan(REPO_ROOT, checker.scan_files(REPO_ROOT, []))
    left = [c for c in found if not (waived(c.first) or waived(c.second))]
    assert left == [], "\n".join(f"{c.first} ~ {c.second}" for c in left)
