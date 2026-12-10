"""The gate that keeps each shared mechanism in its one home.

Pins, per rule, what it must catch (the shapes the copies actually had), what it
must leave alone (near-misses), that the rule's own home is exempt, the waiver
and its minimum reason, and that it is diff-scoped. It also pins the gate's copy
of the status groups to the real module, since the script cannot import it.
"""

import importlib.util
import subprocess
from pathlib import Path

import pytest
from loregarden.core.background import InlineSwitch
from loregarden.models.domain import status_groups
from tests.repo_paths import REPO_ROOT

_SCRIPTS = REPO_ROOT / ".lefthook" / "scripts"
_CHECKER_PATH = _SCRIPTS / "py_one_home_check.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("py_one_home_check", _CHECKER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_checker()

_TIMER = (
    "async def run_thing_loop(seconds):\n"
    "    while True:\n"
    "        await asyncio.sleep(seconds)\n"
    "        await asyncio.to_thread(tick)\n"
)
_FAIL_BY_HAND = (
    "def settle(session, run, message):\n"
    "    ensure_terminal_usage_status(session, run, interrupted=True)\n"
    "    set_run_status(run, RunStatus.FAILED, failure_text=message)\n"
)

FLAGGED = {
    "status-group": {
        "terminal_tuple": "S = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)\n",
        "terminal_reordered_set": (
            "S = {RunStatus.CANCELLED, RunStatus.SUCCEEDED, RunStatus.FAILED}\n"
        ),
        "in_progress_list_inline": (
            "q = col(AgentRun.status).in_([RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION])\n"
        ),
        "unfinished_frozenset": (
            "S = frozenset({RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION})\n"
        ),
        "closed_tickets": "S = (TicketState.DONE, TicketState.WONT_DO)\n",
        "settled_tickets": ("S = {TicketState.DONE, TicketState.WONT_DO, TicketState.PARKED}\n"),
        "qualified_enum": ("S = (enums.TicketState.DONE, enums.TicketState.WONT_DO)\n"),
    },
    "periodic-loop": {
        "while_true": _TIMER,
        "guarded": (
            "async def run_x(seconds):\n"
            "    while True:\n"
            "        try:\n"
            "            await asyncio.sleep(seconds)\n"
            "            await asyncio.to_thread(tick)\n"
            "        except asyncio.CancelledError:\n"
            "            raise\n"
        ),
        "nested_in_try_finally": (
            "async def run_x(seconds):\n"
            "    try:\n"
            "        while enabled():\n"
            "            await asyncio.sleep(seconds)\n"
            "            await asyncio.to_thread(tick)\n"
            "    finally:\n"
            "        cleanup()\n"
        ),
    },
    "inline-switch": {
        "environ_get": 'inline = os.environ.get("LOREGARDEN_SYNC_RUNS") == "1"\n',
        "environ_index": 'inline = os.environ["LOREGARDEN_SYNC_ORCHESTRATION"] == "1"\n',
        "getenv": 'inline = os.getenv("LOREGARDEN_SYNC_RUNS")\n',
    },
    "fail-in-place": {
        "by_hand": _FAIL_BY_HAND,
        "qualified": (
            "def settle(session, run, message):\n"
            "    usage_absent.ensure_terminal_usage_status(session, run, interrupted=True)\n"
            "    run_failure.set_run_status(run, RunStatus.FAILED, failure_text=message)\n"
        ),
    },
}

CLEAN = {
    "status_subset": "S = (RunStatus.SUCCEEDED, RunStatus.FAILED)\n",
    "status_superset": (
        "S = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.QUEUED)\n"
    ),
    "mixed_enums": "S = (RunStatus.FAILED, TicketState.DONE)\n",
    "duplicated_member": "S = (TicketState.DONE, TicketState.DONE, TicketState.WONT_DO)\n",
    "a_single_status": "if run.status in (RunStatus.RUNNING,):\n    pass\n",
    "using_the_group": "q = col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES)\n",
    "sleep_without_thread": (
        "async def wait_for(seconds):\n"
        "    while not done():\n"
        "        await asyncio.sleep(seconds)\n"
    ),
    "sleep_loop_beside_a_thread_call": (
        "async def wait_for(seconds):\n"
        "    while not done():\n"
        "        await asyncio.sleep(seconds)\n\n\n"
        "async def once():\n"
        "    await asyncio.to_thread(tick)\n"
    ),
    "thread_without_sleep": (
        "async def drain(items):\n    for item in items:\n        await asyncio.to_thread(item)\n"
    ),
    "sync_loop": "def loop():\n    while True:\n        time.sleep(1)\n        tick()\n",
    "run_every": "async def start():\n    await run_every(5, tick, logger=logger, what='x')\n",
    "other_env_var": 'debug = os.environ.get("LOREGARDEN_DEBUG") == "1"\n',
    "switch_through_core": "inline = runs_inline(InlineSwitch.RUNS)\n",
    "usage_not_interrupted": (
        "def settle(session, run, message):\n"
        "    ensure_terminal_usage_status(session, run)\n"
        "    set_run_status(run, RunStatus.FAILED, failure_text=message)\n"
    ),
    "usage_interrupted_false": (
        "def settle(session, run, message):\n"
        "    ensure_terminal_usage_status(session, run, interrupted=False)\n"
        "    set_run_status(run, RunStatus.FAILED, failure_text=message)\n"
    ),
    "sets_succeeded": (
        "def settle(session, run):\n"
        "    ensure_terminal_usage_status(session, run, interrupted=True)\n"
        "    set_run_status(run, RunStatus.SUCCEEDED)\n"
    ),
    "the_two_halves_in_different_functions": (
        "def a(session, run):\n"
        "    ensure_terminal_usage_status(session, run, interrupted=True)\n\n\n"
        "def b(run, message):\n"
        "    set_run_status(run, RunStatus.FAILED, failure_text=message)\n"
    ),
    "using_the_helper": "def settle(session, run, m):\n    fail_run_in_place(session, run, m)\n",
}

_FLAGGED_CASES = [
    pytest.param(rule, source, id=f"{rule}:{name}")
    for rule, cases in FLAGGED.items()
    for name, source in cases.items()
]


def _write(tmp_path: Path, source: str, name: str = "service.py") -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def test_every_rule_has_flagged_cases():
    assert {rule.name for rule in checker.RULES} == set(FLAGGED)


def test_the_gate_knows_exactly_the_real_status_groups():
    """The script runs on the hook's python3 and cannot import the package, so it keeps
    its own copy; this fails the moment the two disagree."""
    real = {
        name: value
        for name, value in vars(status_groups).items()
        if name.isupper() and isinstance(value, frozenset)  # py-org: allow-isinstance
    }
    expected = {
        (type(next(iter(members))).__name__, frozenset(m.name for m in members)): name
        for name, members in real.items()
    }
    assert checker.STATUS_GROUPS == expected


def test_the_gate_knows_exactly_the_real_inline_switches():
    assert checker.INLINE_SWITCHES == {switch.value for switch in InlineSwitch}


@pytest.mark.parametrize(("rule", "source"), _FLAGGED_CASES)
def test_flags_every_copy_shape(tmp_path, rule, source):
    found = checker.violations_in(_write(tmp_path, source), repo=None)
    assert [message.split(":", 1)[0] for _, _, message in found] == [rule], found


@pytest.mark.parametrize("name", sorted(CLEAN))
def test_leaves_near_misses_alone(tmp_path, name):
    assert checker.violations_in(_write(tmp_path, CLEAN[name]), repo=None) == []


@pytest.mark.parametrize("rule", checker.RULES, ids=lambda rule: rule.name)
def test_a_rules_own_home_is_exempt_from_it(tmp_path, rule):
    source = next(iter(FLAGGED[rule.name].values()))
    home = _write(tmp_path, source, name="/".join(rule.home))
    assert checker.violations_in(home, repo=None) == []


def test_a_home_is_exempt_only_from_its_own_rule(tmp_path):
    home = _write(tmp_path, _FAIL_BY_HAND, name="loregarden/core/periodic.py")
    assert len(checker.violations_in(home, repo=None)) == 1


def test_tests_are_not_graded():
    assert checker._is_test(Path("server/tests/test_anything.py"))
    assert checker._is_test(Path("server/conftest.py"))
    assert not checker._is_test(Path("server/loregarden/services/runs/run_service.py"))


def test_a_waiver_with_a_reason_passes(tmp_path):
    source = (
        "# py-org: allow-own-copy - a display order, not a membership test\n"
        "S = (TicketState.DONE, TicketState.WONT_DO)\n"
    )
    assert checker.violations_in(_write(tmp_path, source), repo=None) == []


@pytest.mark.parametrize("reason", ["", " - ok", " -   because"])
def test_a_waiver_without_a_real_reason_does_not(tmp_path, reason):
    source = f"S = (TicketState.DONE, TicketState.WONT_DO)  # py-org: allow-own-copy{reason}\n"
    found = checker.violations_in(_write(tmp_path, source), repo=None)
    assert len(found) == 1
    assert "no real reason" in found[0][2]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo_with_an_old_copy(tmp_path: Path) -> Path:
    """A committed module holding a copy, as the tree held before the refactors."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "service.py").write_text(
        _FAIL_BY_HAND + "\n\ndef other():\n    return 1\n", encoding="utf-8"
    )
    _git(repo, "add", "service.py")
    _git(repo, "commit", "-q", "-m", "seed")
    return repo


def test_a_copy_that_predates_the_change_passes_an_edit_elsewhere(repo_with_an_old_copy):
    module = repo_with_an_old_copy / "service.py"
    module.write_text(module.read_text().replace("return 1", "return 2"), encoding="utf-8")
    _git(repo_with_an_old_copy, "add", "service.py")
    assert (
        checker.main(["--repo", str(repo_with_an_old_copy), "--scope", "staged", str(module)]) == 0
    )


def test_an_edit_to_the_copy_makes_it_this_changes(repo_with_an_old_copy, capsys):
    module = repo_with_an_old_copy / "service.py"
    module.write_text(module.read_text().replace("message)\n", "message[:80])\n"), encoding="utf-8")
    _git(repo_with_an_old_copy, "add", "service.py")
    assert (
        checker.main(["--repo", str(repo_with_an_old_copy), "--scope", "staged", str(module)]) == 1
    )
    assert "service.py:1: fail-in-place:" in capsys.readouterr().out


def test_a_new_module_with_a_copy_fails(repo_with_an_old_copy, capsys):
    module = _write(repo_with_an_old_copy, _TIMER, name="poller.py")
    _git(repo_with_an_old_copy, "add", "poller.py")
    assert (
        checker.main(["--repo", str(repo_with_an_old_copy), "--scope", "staged", str(module)]) == 1
    )
    assert "poller.py:1: periodic-loop:" in capsys.readouterr().out


def test_the_tree_holds_no_copy_outside_its_home():
    """Whole-tree, not diff-scoped: after the refactors every copy is gone, so any
    finding here is either a regression or a copy that needs its waiver."""
    package = REPO_ROOT / "server" / "loregarden"
    found = [
        f"{path.relative_to(REPO_ROOT)}:{lineno}: {message}"
        for path in sorted(package.rglob("*.py"))
        for lineno, _, message in checker.violations_in(path, repo=None)
    ]
    assert found == []


def test_it_runs_wherever_the_ref_writers_gate_runs():
    lefthook = (REPO_ROOT / "lefthook.yml").read_text()
    assert "py_one_home_check.py {staged_files}" in lefthook
