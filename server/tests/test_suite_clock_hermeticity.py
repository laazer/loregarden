"""An absolute bound on a measured duration is a flake waiting for a slow machine.

The second half of this module refuses the sibling shape: a test that *waits*
on real time — a real sleep, a short real deadline it waits out or races, a
subprocess that sleeps a few seconds before doing the thing under test. See
`test_no_unreviewed_real_time_wait` below.

`lg-workflow-integrity-668` was filed after a suite that had passed for months
failed wholesale on an unrelated branch. Its clock dimension was first attacked
by swapping `datetime.datetime` for a drifting subclass; that produced 48
"findings", every one an artifact of the instrument, because a subclass swap
cannot reach a module that already did `from datetime import datetime`. That
negative result is recorded on the ticket.

This is the replacement, and it targets a shape rather than simulating time.
`test_elapsed_ms_measures_the_briefing_and_not_the_telemetry_write` asserted
`elapsed_ms < 250`. The property it owned was that an injected 400ms write delay
was *excluded* from the figure; the absolute bound additionally asserted the
briefing itself was fast, which no criterion claimed. CI failed it at 364ms with
the exclusion working correctly.

So: find every assertion that bounds a measured duration from above by a bare
literal, and require each to be either fixed or named here with its reason.
Verified against the known defect — run over the pre-fix revision of that file,
the scan reports exactly that line.
"""

from __future__ import annotations

import ast
import functools
import re
from dataclasses import dataclass
from pathlib import Path

_CONTROL_FLOW_NODES = (ast.Break, ast.Return)

import pytest
from tests.source_ast import parse_source

TESTS_DIR = Path(__file__).parent

#: Identifier fragments that mark a value as a *measured* quantity rather than a
#: configured one. A bound on `DISCOVERY_TIMEOUT_SECONDS` is an assertion about a
#: constant and cannot fail under load; a bound on `elapsed` can.
MEASURED = (
    "elapsed",
    "duration",
    "_ms",
    "seconds",
    "secs",
    "took",
    "latency",
    "runtime",
    "wall",
    "waited",
    "spread",
    "monotonic",
    "perf_counter",
)

#: Bounds that must stay real, with the reason each one does. AC4 of the ticket:
#: named here so a future blanket clock fixture cannot disable them silently.
#:
#: Keyed by (file name, the comparison as `ast.unparse` renders it) rather than by
#: line number, so ordinary edits above them do not require touching this table.
ALLOWED: dict[tuple[str, str], str] = {
    (
        "test_shutdown_drain.py",
        "report.waited_seconds < 2.0",
    ): "A zero-second window must not wait. Two orders of magnitude of margin on "
    "a wait whose correct value is 0.0, so load cannot plausibly reach it.",
    (
        "test_runtime_effort.py",
        "cold_elapsed < 2.0",
    ): "The 2s budget is criterion B6 of lg-bug-hole-689, and the quantity under test "
    "*is* wall-clock: before the fix the payload took ~61s because three discovery "
    "probes ran in sequence on the calling thread. There is no second measured "
    "quantity to compare against — a bound relative to the probes would be satisfied "
    "by the defect, since the probes are exactly what must no longer be waited for. "
    "It times `runtime_options_payload` as the endpoint calls it, not the HTTP round "
    "trip: on a loaded CI runner the round trip once took 3.89s while the payload "
    "inside it took its usual ~0.76s (three bounded 0.25s joins), so a round-trip "
    "bound measured CI load rather than the fix. 0.76s held under 14 CPU-bound "
    "processes locally.",
    (
        "test_runtime_effort.py",
        "second_elapsed < 1.0",
    ): "Same ticket, the second-caller path: a request arriving while the probes are "
    "already in flight must not queue behind them. Also genuinely wall-clock, also "
    "with no relative form that the defect would fail — the unfixed code made this "
    "caller wait the full probe. Timed on the payload for the same reason as above.",
}


def _identifier(node: ast.expr) -> str:
    """The name a value is known by, looking through calls, attributes and arithmetic."""
    match node:
        case ast.Name(id=name):
            return name
        case ast.Attribute(attr=attr):
            return attr
        case ast.Call(func=ast.Name(id="max" | "min" | "round"), args=[first, *_]):
            return _identifier(first)
        case ast.Subscript(value=inner) | ast.Call(func=inner):
            return _identifier(inner)
        case ast.BinOp(left=left, right=right):
            return _identifier(left) or _identifier(right)
        case _:
            return ""


def _is_literal_number(node: ast.expr) -> bool:
    """A bare numeric literal, including a signed or arithmetic one like `0.4 * 1000`."""
    match node:
        case ast.Constant(value=bool()):
            return False
        case ast.Constant(value=int() | float()):
            return True
        case ast.UnaryOp(operand=operand):
            return _is_literal_number(operand)
        case ast.BinOp(left=left, right=right):
            return _is_literal_number(left) and _is_literal_number(right)
        case _:
            return False


def _measures_duration(node: ast.expr) -> bool:
    """A measured quantity, as opposed to a configured one.

    An ALL_CAPS name is a constant by convention — `DISCOVERY_TIMEOUT_SECONDS >
    15.0` asserts a config value and no amount of load changes it. Flagging those
    would train readers to waive the check, which is how a guard stops guarding.
    """
    name = _identifier(node)
    if name.isupper():
        return False
    return any(fragment in name.lower() for fragment in MEASURED)


def _is_bounded_above(lesser: ast.expr, greater: ast.expr) -> bool:
    """Whether `lesser < greater` caps a measured duration with a literal ceiling."""
    return _measures_duration(lesser) and _is_literal_number(greater)


def _caps_a_duration(comparison: ast.Compare) -> bool:
    """Only an *upper* bound can fail on a slow machine.

    `elapsed > 1.0` asserts work happened and load only makes it truer; `elapsed
    < 3` is the one that breaks. Chains are walked pairwise, so the middle term
    of `3.5 < elapsed < 8` is correctly seen as capped by 8.
    """
    operands = [comparison.left, *comparison.comparators]
    for index, operator in enumerate(comparison.ops):
        left, right = operands[index], operands[index + 1]
        match operator:
            case ast.Lt() | ast.LtE() if _is_bounded_above(left, right):
                return True
            case ast.Gt() | ast.GtE() if _is_bounded_above(right, left):
                return True
    return False


def _bounds_in(source: str) -> list[str]:
    """Every `assert` that caps a measured duration with a numeric literal."""
    found: list[str] = []
    for node in ast.walk(parse_source(source)):
        if not isinstance(node, ast.Assert):  # py-org: allow-isinstance
            continue
        for comparison in ast.walk(node.test):
            if isinstance(comparison, ast.Compare) and _caps_a_duration(  # py-org: allow-isinstance
                comparison
            ):
                found.append(ast.unparse(comparison))
    return found


def _flagged() -> list[tuple[str, str]]:
    """(file name, expression) for every flagged bound in the suite but this file.

    A flagged bound names its quantity, so its file's text holds a MEASURED
    fragment; files without one are not parsed. Parsing every test module was
    most of a 10s test on CI. `test_the_allowlist_has_no_stale_entries` reads
    the same list, so a filter that dropped a real bound fails it.
    """
    found: list[tuple[str, str]] = []
    for path in sorted(TESTS_DIR.rglob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        source = path.read_text()
        lowered = source.lower()
        if "assert" not in source or not any(f in lowered for f in MEASURED):
            continue
        found.extend((path.name, expression) for expression in _bounds_in(source))
    return found


def test_no_unreviewed_absolute_bound_on_a_measured_duration():
    """Every such bound is either gone or named in ALLOWED with its reason."""
    unreviewed = [
        f"{name}: {expression}"
        for name, expression in _flagged()
        if (name, expression) not in ALLOWED
    ]

    assert not unreviewed, (
        "These assertions bound a measured duration by an absolute literal, so they "
        "pass on an idle machine and fail under load:\n  "
        + "\n  ".join(unreviewed)
        + "\n\nAssert the property you mean instead — usually by comparing two measured "
        "quantities, which scales with the machine — or add an entry to ALLOWED in "
        f"{Path(__file__).name} saying why this one must stay real."
    )


def test_the_scan_finds_the_defect_it_was_built_from():
    """A control. Without it, a scan that silently matched nothing would look identical
    to a clean suite — which is how the DNS hole survived: the guard ran and found
    nothing because it was pointed at the wrong layer."""
    regressed = (
        "def test_x():\n    _assemble(session)\n    assert _rows(db, run.id)[0].elapsed_ms < 250\n"
    )
    assert _bounds_in(regressed) == ["_rows(db, run.id)[0].elapsed_ms < 250"]


def test_a_duration_is_seen_under_the_other_names_it_goes_by():
    """Four shapes the first scan missed, two of which failed a push under load."""
    bounds = ["waited < 1.0", "spread < 0.75", "max(elapsed) < 10.0", "time.monotonic() - t < 1.0"]
    for bound in bounds:
        assert _bounds_in(f"def test_x():\n    assert {bound}\n") == [bound]


def test_a_configured_constant_is_not_a_measured_duration():
    """`DISCOVERY_TIMEOUT_SECONDS > 15.0` asserts a config value, and no amount of
    load changes it. Flagging it would train readers to waive the check."""
    assert _bounds_in("def test_x():\n    assert DISCOVERY_TIMEOUT_SECONDS > 15.0\n") == []


def test_a_lower_bound_is_not_flagged():
    """Load only makes `elapsed > 1.0` truer. Flagging it would bury the bounds
    that can actually fail among ones that cannot."""
    assert _bounds_in("def test_x():\n    assert elapsed > 1.0\n") == []


def test_the_middle_of_a_chain_is_seen_as_capped():
    """`3.5 < elapsed < 8` caps `elapsed` at 8 even though it is neither operand
    of a single comparison — the chain has to be walked pairwise."""
    assert _bounds_in("def test_x():\n    assert 3.5 < elapsed < 8\n") == ["3.5 < elapsed < 8"]


def test_the_allowlist_has_no_stale_entries():
    """An entry that no longer matches anything is fiction, and fiction in a
    waiver table is how the table stops being read. If a bound was fixed or
    rewritten, its reason goes with it."""
    flagged = set(_flagged())

    stale = sorted(set(ALLOWED) - flagged)
    assert not stale, (
        "These ALLOWED entries match no assertion any more — delete them:\n  "
        + "\n  ".join(f"{name}: {expression}" for name, expression in stale)
    )


# ---------------------------------------------------------------------------
# Real-time waits.
#
# `test_cli_agent_turn_timeout.py` gave a fake CLI a real 1s deadline. At load
# 17.78 per cpu the fake had not printed by then, and the red blocked
# lg-carry-product-896's landing. A test that sleeps, or hands the code under
# test a deadline short enough to wait out, measures the host as much as the
# code. lg-build-verification-3408 is the census this rule was built from.
#
# Shapes the rule refuses (class (a) of the census):
#   * `time.sleep(x)` / `asyncio.sleep(x)` with x not a literal 0, outside a
#     polling loop. A `while` loop, or a `for` loop that can `break` or
#     `return`, is waiting *for a condition* (class (c)) and is not refused.
#   * A deadline keyword (`timeout`, `*_timeout`, `deadline`, `grace*`, `*ttl*`,
#     `wait_seconds`) given a literal under DEADLINE_CEILING_SECONDS, on any
#     call but a standard bounded wait (`join`, `Event.wait`, `wait_for`, ...),
#     where it bounds a wait for something that should happen and only costs
#     time when the test is already failing.
#   * A subprocess argv or shell string that runs `sleep N` for N under
#     KEEPALIVE_FLOOR_SECONDS: a delay the test waits through. Longer sleeps keep
#     a process alive until it is killed (class (b)) and are not refused.
# ---------------------------------------------------------------------------

#: A literal deadline below this is one a test waits out or races; above it, a
#: deadline is a safety net that expires only when the test already failed.
DEADLINE_CEILING_SECONDS = 5.0

#: A subprocess `sleep` this long or longer is a keep-alive killed by the test.
KEEPALIVE_FLOOR_SECONDS = 10.0

#: The keyword names a duration: it ends in the deadline word, or in that word and
#: a unit. `timeout_extra` (a count of timed-out rows) is not one.
_DEADLINE_KEYWORD = re.compile(
    r"(?:^|_)(?:timeout|deadline|grace|ttl)(?:_(?:seconds|secs|ms))?$|^wait_seconds$"
)
_SHELL_SLEEP = re.compile(r"(?:^|[;&|(\s])sleep\s+(\d*\.?\d+)")
_NUMBER = re.compile(r"\d*\.?\d+")

#: Waits that return as soon as their condition holds; the bound is a safety net.
#: `TimeoutExpired` is the exception a fake raises, not a wait.
BOUNDED_WAITS = frozenset(
    {"join", "wait", "wait_for", "result", "get", "acquire", "communicate", "TimeoutExpired"}
)

#: Real-time waits that must stay real, with the reason each does: a keep-alive
#: nothing waits on (b), a bounded poll the rule cannot see is one (c), or a
#: property that is genuinely about wall-clock time (d).
#:
#: Keyed by (file name, enclosing function's dotted name, the call as
#: `ast.unparse` renders it), so edits elsewhere in the file need no change here.
ALLOWED_WAITS: dict[tuple[str, str, str], str] = {
    (
        "test_capacity_run.py",
        "test_the_cli_runs_the_command_in_the_callers_directory",
        "argparse.Namespace(held_command=['--', 'true'], footprint='light', cpus=0.0, memory_mb=0, label='pytest', pool=CapacityPool.HOST.value, stall_timeout=1.0, ttl=None, expect=None, workspace=None, parent_lease='', priority=None, started_file='started', capacity_class='ordinary', repo=None, push_command=None, run_timeout=None)",
    ): "Not a wait: `run_holding` is mocked, so stall_timeout is only a field of the "
    "parsed-args stand-in and nothing ever waits on it.",
    (
        "test_capacity_run.py",
        "test_the_cli_exits_75_when_the_line_stopped_moving",
        "argparse.Namespace(held_command=['--', 'true'], footprint='heavy', cpus=0.0, memory_mb=0, label='pytest', pool=CapacityPool.HOST.value, stall_timeout=1.0, ttl=None, expect=None, workspace=None, parent_lease='', priority=None, started_file=None, capacity_class='ordinary', repo=None, push_command=None, run_timeout=None)",
    ): "Not a wait: `run_holding` is mocked to raise CapacityQueueStalled; stall_timeout is "
    "only a field of the parsed-args stand-in.",
    (
        "test_docker_subprocess.py",
        "test_run_docker_builds_expected_argv_and_never_raises_on_exit_code",
        "run_docker(['ps', '-q'], timeout=3.0)",
    ): "Not a wait: subprocess.run is mocked, and the test asserts the timeout is passed "
    "through unchanged.",
    (
        "test_gate_capacity.py",
        "test_a_gate_child_gives_up_only_when_nothing_holding_capacity_finishes",
        "acquire_gate_capacity(session, DockerFootprint.SERVICE, ticket=ticket, workspace=workspace, transition='implement_to_verify', ttl_seconds=600, wait_seconds=2.0, parent_lease_id=parent.lease_id)",
    ): "Not real time: `_drive_retry` patches retry_while_pool_moves' clock and sleep, so "
    "2.0 is seconds on the test's own clock.",
    (
        "test_agent_transport.py",
        "test_the_agent_keeps_writing_after_its_spawner_lets_go",
        "first.readline(timeout=0.1)",
    ): "The beat of a `while` poll with a 10s monotonic give-up, waiting for the agent's "
    "first line: a pass leaves at that line, and no assertion depends on the beat's length.",
    (
        "test_review_launcher.py",
        "test_a_build_that_ignores_sigterm_is_killed",
        '_workspace(repo, f"""launch:\\n  command: ["sh", "-c", "trap \'\' TERM; touch {trapped}; while :; do sleep 0.1; done"]\\n""")',
    ): "A keep-alive: the build ignores SIGTERM and loops until `stop` SIGKILLs it. The test "
    "syncs on the marker the shell touches once its trap is set, and nothing waits on the sleep.",
    (
        "test_sandbox_snapshot_lock.py",
        "_hold_in_a_real_process",
        "time.sleep(30)",
    ): "A keep-alive in a child process: the lock holder sleeps until the parent SIGKILLs it, "
    "and nothing waits on the sleep. An Event wait would deadlock the killed child (docstring).",
    (
        "test_orphaned_temp_processes.py",
        "test_the_wait_for_a_pid_to_die_is_scaled_by_the_machine_load",
        "_wait_gone(os.getpid(), timeout=0.1)",
    ): "Not real time: the module's `time` is a _SteppedClock in this test, so 0.1 is fake "
    "seconds advanced by the helper's own sleeps.",
}


@dataclass(frozen=True)
class RealTimeWait:
    """One call that waits on real time, and which shape it is."""

    scope: str
    call: str
    shape: str


def _literal_seconds(node: ast.expr) -> float | None:
    """The value of a numeric literal, or None for anything computed."""
    if not _is_literal_number(node):
        return None
    return float(eval(compile(ast.Expression(node), "<literal>", "eval")))  # noqa: S307 - a literal


def _dotted(func: ast.expr) -> str:
    match func:
        case ast.Name(id=name):
            return name
        case ast.Attribute(value=inner, attr=attr):
            return f"{_dotted(inner)}.{attr}"
        case _:
            return "?"


def _polls(loop: ast.stmt) -> bool:
    """A loop that waits for a condition rather than for time to pass."""
    match loop:
        case ast.While():
            return True
        case _:
            return any(
                isinstance(node, _CONTROL_FLOW_NODES)  # py-org: allow-isinstance
                for node in ast.walk(loop)
            )


def _short_subprocess_sleep(argument: ast.expr) -> bool:
    """An argv list or shell string, in `argument`, that sleeps a short while."""
    for node in ast.walk(argument):
        match node:
            case ast.Constant(value=str(text)):
                found = _SHELL_SLEEP.search(text)
                if found and 0 < float(found.group(1)) < KEEPALIVE_FLOOR_SECONDS:
                    return True
            case ast.List(elts=items) | ast.Tuple(elts=items):
                words = [
                    item.value if isinstance(item, ast.Constant) else None for item in items
                ]  # py-org: allow-isinstance
                for word, following in zip(words, words[1:], strict=False):
                    if (
                        word == "sleep"
                        and isinstance(following, str)  # py-org: allow-isinstance
                        and _NUMBER.fullmatch(following)
                        and float(following) < KEEPALIVE_FLOOR_SECONDS
                    ):
                        return True
    return False


def _short_deadline(call: ast.Call) -> bool:
    if _dotted(call.func).rsplit(".", 1)[-1] in BOUNDED_WAITS:
        return False
    for keyword in call.keywords:
        if keyword.arg is None or not _DEADLINE_KEYWORD.search(keyword.arg):
            continue
        seconds = _literal_seconds(keyword.value)
        if seconds is not None and 0 < seconds < DEADLINE_CEILING_SECONDS:
            return True
    return False


def _real_sleep(call: ast.Call) -> bool:
    if _dotted(call.func) not in {"time.sleep", "sleep", "asyncio.sleep"} or not call.args:
        return False
    return _literal_seconds(call.args[0]) != 0


class _WaitFinder(ast.NodeVisitor):
    """Walks a test module keeping the enclosing function and loops in view."""

    def __init__(self) -> None:
        self.scope: list[str] = []
        self.loops: list[ast.stmt] = []
        self.found: list[RealTimeWait] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        outer, self.loops = self.loops, []
        self.generic_visit(node)
        self.loops = outer
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_While(self, node: ast.While | ast.For | ast.AsyncFor) -> None:
        self.loops.append(node)
        self.generic_visit(node)
        self.loops.pop()

    visit_For = visit_AsyncFor = visit_While

    def visit_Call(self, node: ast.Call) -> None:
        shape = ""
        if _real_sleep(node):
            if not any(_polls(loop) for loop in self.loops):
                shape = "sleep"
        elif _short_deadline(node):
            shape = "deadline"
        if not shape and any(_short_subprocess_sleep(argument) for argument in node.args):
            shape = "subprocess sleep"
        if shape:
            wait = RealTimeWait(".".join(self.scope) or "<module>", ast.unparse(node), shape)
            if wait not in self.found:
                self.found.append(wait)
        self.generic_visit(node)


def _waits_in(source: str) -> list[RealTimeWait]:
    finder = _WaitFinder()
    finder.visit(parse_source(source))
    return finder.found


#: The text every flagged wait leaves in its file: the word `sleep`, or a deadline
#: keyword given a number. Looser than the finder on purpose: it only decides
#: which files are parsed, so it may admit a file with no wait but not skip one.
_WAIT_TEXT = re.compile(
    r"sleep|(?:(?:timeout|deadline|grace|ttl)(?:_(?:seconds|secs|ms))?|wait_seconds)"
    r"\s*=\s*[-+~(\d.]"
)


@functools.cache
def _flagged_waits() -> tuple[tuple[str, RealTimeWait], ...]:
    """(file name, wait) for every real-time wait in the suite but this file.

    Files whose text can hold no wait are not parsed, for the same reason `_flagged`
    skips them; the stale-entry test reads this list too. Naming a deadline word was
    not filter enough: it admitted 522 of 1,310 files, and the scan took 7s on a
    loaded CI runner. Cached, since the two tests that read it want one answer.
    """
    found: list[tuple[str, RealTimeWait]] = []
    for path in sorted(TESTS_DIR.rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        source = path.read_text()
        if not _WAIT_TEXT.search(source):
            continue
        found.extend((path.name, wait) for wait in _waits_in(source))
    return tuple(found)


@pytest.mark.registry
def test_no_unreviewed_real_time_wait():
    """Every real sleep or short real deadline is gone or named in ALLOWED_WAITS."""
    unreviewed = [
        f"{name}::{wait.scope}: {wait.call}  [{wait.shape}]"
        for name, wait in _flagged_waits()
        if (name, wait.scope, wait.call) not in ALLOWED_WAITS
    ]

    assert not unreviewed, (
        "These tests wait on real time, so they pass on an idle machine and fail "
        "under load (or just cost the suite their wait):\n  "
        + "\n  ".join(unreviewed)
        + "\n\nDo not wait for time to pass. Instead:\n"
        "  * patch the module's own clock: mock.patch.object(module.time, 'monotonic' "
        "| 'time', ...) or an injected clock, and step it past the deadline;\n"
        "  * pass a zero deadline and sync on an event or a file marker instead of a "
        "head start (see `_popen_once_written` in test_cli_agent_turn_timeout.py);\n"
        "  * wait *for a condition* in a bounded `while` loop, never for a duration.\n"
        "If this wait must stay real — a keep-alive nothing waits on, a poll this "
        "scan cannot see, or a property that is about wall-clock time — add it to "
        f"ALLOWED_WAITS in {Path(__file__).name} with the reason."
    )


def test_the_wait_scan_finds_the_defect_it_was_built_from():
    """A control: the shape of lg-carry-product-896's red, and its siblings."""
    source = (
        "def test_x():\n"
        "    time.sleep(0.25)\n"
        "    run(argv, timeout=1)\n"
        "    subprocess.Popen(['/bin/sh', '-c', 'sleep 1; printf done'])\n"
        "    subprocess.Popen(['sleep', '2'])\n"
    )
    assert [wait.shape for wait in _waits_in(source)] == [
        "sleep",
        "deadline",
        "subprocess sleep",
        "subprocess sleep",
    ]


@pytest.mark.parametrize(
    "call",
    [
        "time.sleep(0.25)",
        "subprocess.Popen(['sh', '-c', 'sleep 1; printf done'])",
        "run(argv, timeout=1)",
        "run(argv, timeout = .5)",
        "run(argv, connect_timeout_ms=(\n    1 + 2\n))",
        "run(argv, ttl_seconds=+1)",
        "run(argv, wait_seconds=1)",
    ],
)
def test_the_text_filter_admits_every_shape_the_finder_flags(call):
    """A file the filter skips is never parsed, so a shape it cannot see is unguarded."""
    source = f"def test_x():\n    {call}\n"
    assert _waits_in(source), "the finder must flag this, or the case proves nothing"
    assert _WAIT_TEXT.search(source)


def test_waiting_for_a_condition_is_not_a_real_time_wait():
    """A bounded poll, a safety-net join, a zero deadline and a keep-alive all pass:
    none of them waits for time when the code under test is right."""
    source = (
        "def test_x():\n"
        "    while not marker.exists():\n"
        "        time.sleep(0.01)\n"
        "    for _ in range(50):\n"
        "        if done():\n"
        "            break\n"
        "        time.sleep(0.01)\n"
        "    thread.join(timeout=1)\n"
        "    ready.wait(timeout=0.5)\n"
        "    run(argv, timeout=0)\n"
        "    run(argv, timeout=30)\n"
        "    subprocess.Popen(['sleep', '60'])\n"
        "    time.sleep(0)\n"
    )
    assert _waits_in(source) == []


def test_a_keyword_that_only_mentions_a_timeout_is_not_a_deadline():
    """`timeout_extra=3` seeds three timed-out rows; `failure_ttl_seconds=0.01` is a TTL."""
    source = "def test_x():\n    seed(timeout_extra=3)\n    cache(failure_ttl_seconds=0.01)\n"
    assert [wait.call for wait in _waits_in(source)] == ["cache(failure_ttl_seconds=0.01)"]


def test_a_wait_is_named_by_its_enclosing_function():
    """Fakes defined inside a test are named under it, so ALLOWED keys are unambiguous."""
    source = "def test_x():\n    def slow():\n        time.sleep(1.0)\n"
    assert _waits_in(source) == [RealTimeWait("test_x.slow", "time.sleep(1.0)", "sleep")]


@pytest.mark.registry
def test_the_wait_allowlist_has_no_stale_entries():
    """Same rule as ALLOWED: a waiver that matches nothing is deleted with its wait."""
    flagged = {(name, wait.scope, wait.call) for name, wait in _flagged_waits()}

    stale = sorted(set(ALLOWED_WAITS) - flagged)
    assert not stale, "These ALLOWED_WAITS entries match nothing any more — delete them:\n  " + (
        "\n  ".join(" :: ".join(entry) for entry in stale)
    )
