"""Every message this change adds fits the one row a person reads it in.

R5 of the spec (artifact d9a500b4, A5.1-A5.5) and D1 of the design artifact
(309a8c4b). `client/src/components/TicketAttention.tsx:168` renders
`firstLine(block)` and nothing else, and `TicketAttention.css:68-75` makes
`.attn-text` one `white-space: nowrap` ellipsised line. Measured on the live
database: 118 of 131 blocking texts have a first line over 140 characters, so
today not one live block is readable where it is read.

The bound is 140 because `TEASER_CHARS = 140` is this repository's own existing
number for "too long to read here". Its provenance is softer than it looks —
that constant gates the Read button, the CSS does the clipping — and the design
artifact records that honestly. It is used anyway because a second number
argued from nothing would be worse.

The enumeration is the hard part, and it is why these tests read module-level
constants rather than grepping for string literals: a message that is not a
constant is a message nobody listed, and `test_every_added_message_is_a_named_constant`
is the floor that stops the enumeration from quietly emptying.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path
from string import Formatter
from types import ModuleType, SimpleNamespace

import pytest
from loregarden.services.gates import gate_tree_guard
from loregarden.services.stages.stage_timeouts import STAGE_TIMEOUT_BUDGETS
from tests import toolchain, unavailable_register
from tests.repo_paths import OWN_CHECKOUT_ROOT

#: D1's budget. Not a style preference: the row ellipsises past it.
FIRST_LINE_CHARS = 140

#: A message constant's name ends in one of these. Naming the convention here
#: rather than listing every constant means a new message joins the enumeration
#: by being named, not by someone remembering to add it to a test.
SUFFIXES = ("_MESSAGE", "_LINE", "_WARNING", "_SUMMARY")

#: Modules this change adds reader-facing messages to, and the floor each must
#: meet. A module that drops to zero named messages has moved its copy back into
#: an f-string nothing can check.
MESSAGE_MODULES = {
    "gate_tree_guard": 2,
    "unavailable_register": 2,
    "suite_timing": 2,
}

#: Stand-ins for a template's fields, at about the length the real value has.
#: A placeholder filled with its own short name would hide a message that only
#: breaks the budget once a path or a run code is in it.
FILLERS = {
    "files": "server/loregarden/services/gates/gate_runner.py, server/tests/conftest.py",
    "paths": "server/loregarden/services/gates/gate_runner.py, server/tests/conftest.py",
    "command": "uv run pytest -q -n auto --dist loadgroup tests/",
    "run": "run_abc123",
    "run_code": "run_abc123",
    "nodeid": "tests/test_tmux_reaper.py::test_the_reaper_kills_an_orphan",
    "tool": "ssh-keygen",
    "feature": "a signing key for the commit-signing guards",
    "var": "LOREGARDEN_EXPECT_OPTIONAL_TOOLS",
    "path": "/home/runner/work/loregarden/.profile/client-jest.json",
}
#: Any filler for a count-shaped field. Two digits, because 8 and 46 both occur.
COUNT_FILLER = "12"
COUNT_FIELD = re.compile(r"^(n|k|m|p|count|total|shard|shards|of|named|more|seconds)$", re.I)

#: A message must say what to do next. One of these words is how a test can tell.
NEXT_ACT = re.compile(
    r"\b(re-?run|install|unset|set|review|read|check|finish|abort|wait|leave|see)\b", re.I
)

SCRIPTS = OWN_CHECKOUT_ROOT / ".github" / "scripts"


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def controller_identity(monkeypatch) -> None:
    """Drive the session hook as the CONTROLLER, whatever process this test is in.

    `unavailable_register.pytest_sessionfinish` returns before it prints or
    escalates when `PYTEST_XDIST_WORKER` is set, because the controller reports
    for the whole run; `_write_sidecar` suffixes its path per worker for the
    same reason. CI runs this shard as `pytest -n auto --dist loadgroup`
    (`.github/workflows/ci.yml:183`), so under CI every test body here runs
    inside a worker and would inherit that identity while asserting the
    controller's behaviour — green serially, red the one way CI invokes it.

    The product branch is right; the ambient variable is what these tests must
    not pick up by accident. A case that is genuinely about worker behaviour
    sets the variable itself, deliberately.
    """
    monkeypatch.delenv(unavailable_register.WORKER_ENV, raising=False)


@pytest.fixture(name="modules", scope="module")
def modules_fixture() -> dict[str, ModuleType]:
    return {
        "gate_tree_guard": gate_tree_guard,
        "unavailable_register": unavailable_register,
        "suite_timing": _load(SCRIPTS / "suite_timing.py"),
    }


def _constants(module: ModuleType) -> dict[str, str]:
    return {
        name: value
        for name, value in vars(module).items()
        if name.endswith(SUFFIXES) and isinstance(value, str)
    }


def _rendered(template: str) -> str:
    """The template with every field filled at about its real length."""
    fields = {
        field
        for _text, field, _spec, _conv in Formatter().parse(template)
        if field is not None and field != ""
    }
    values = {
        field: COUNT_FILLER if COUNT_FIELD.match(field) else FILLERS.get(field, field)
        for field in fields
    }
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError) as exc:  # a positional or nested field
        raise AssertionError(f"{template!r} cannot be rendered for measurement: {exc}") from exc


def _messages(modules: dict[str, ModuleType]) -> list[tuple[str, str, str]]:
    """`(module, constant name, rendered text)` for every message the change adds."""
    return [
        (module_name, name, _rendered(template))
        for module_name, module in modules.items()
        for name, template in sorted(_constants(module).items())
    ]


# -- A5.1: the bound, over every message, enumerated -----------------------------------


def test_every_added_message_is_a_named_constant(modules):
    """The floor. An emptied enumeration would make every test below vacuously green."""
    counted = {name: len(_constants(module)) for name, module in modules.items()}

    short = {
        name: counted[name] for name, least in MESSAGE_MODULES.items() if counted[name] < least
    }
    assert short == {}, f"these modules' copy is no longer in named constants: {short}"


def test_every_added_message_opens_within_the_row_it_is_read_in(modules):
    """A5.1. Per message, not sampled: a message nobody listed is how one escapes the bound."""
    over = {
        f"{module}.{name}": len(text.splitlines()[0])
        for module, name, text in _messages(modules)
        if len(text.splitlines()[0]) > FIRST_LINE_CHARS
    }

    assert over == {}, f"first lines over {FIRST_LINE_CHARS} chars: {over}"


def test_no_added_message_is_empty_or_whitespace(modules):
    """A constant emptied to pass the bound passes every length test ever written."""
    empty = [f"{module}.{name}" for module, name, text in _messages(modules) if not text.strip()]

    assert empty == []


def test_every_added_message_says_what_to_do_next(modules):
    """A5.2's second half. A cause with no next act leaves the operator where it found them."""
    silent = [
        f"{module}.{name}: {text.splitlines()[0]}"
        for module, name, text in _messages(modules)
        if not NEXT_ACT.search(text.splitlines()[0])
    ]

    assert silent == []


def test_the_enumeration_covers_more_than_one_message(modules):
    """Kills a suffix convention nothing matches, which would pass everything above."""
    assert len(_messages(modules)) >= sum(MESSAGE_MODULES.values())


# -- A5.2: the gate verdicts are complete sentences ------------------------------------

#: Only these are rendered by TicketAttention; the CI log lines are read in a log.
VERDICT_CONSTANTS = ("CONTENDED_MESSAGE", "UNGUARDED_MESSAGE")


@pytest.mark.parametrize("name", VERDICT_CONSTANTS)
def test_a_gate_verdict_opens_with_a_complete_sentence(name):
    """A5.2. A clause ellipsised mid-thought says less than no row at all."""
    text = _rendered(getattr(gate_tree_guard, name))
    first = text.splitlines()[0]

    assert first.endswith("."), f"{name}'s first line is not a finished sentence: {first!r}"
    assert len(first.split(". ")[0]) >= 20, "a first sentence this short names no cause"


@pytest.mark.parametrize("name", VERDICT_CONSTANTS)
def test_a_gate_verdict_names_the_cause_before_the_detail(name):
    """The cause goes first because the first line is all most readers get."""
    first = _rendered(getattr(gate_tree_guard, name)).splitlines()[0].lower()

    assert "could not run" in first or "discard" in first


def test_the_contended_verdict_names_the_run_that_held_the_checkout(modules):
    """D4: the detail after the first line names the files, the command and the run."""
    text = _rendered(gate_tree_guard.CONTENDED_MESSAGE)

    assert "run_abc123" in text


def test_the_contended_verdict_opens_within_the_row_however_many_wrote_the_tree():
    """A5.1 over the BUILDER, not the template: a list-valued field grows the first line.

    `contended_message` interpolates every contending run code into the opening
    sentence uncapped, while the file list beside it is capped at `_NAMED`. Two
    agent runs holding the workspace's shared checkout (which is what
    `run_concurrency.runs_writing_tree` returns, and the union of two attempts'
    contenders at that) already renders 137 characters; three renders 149 and
    is ellipsised in the row it is read in.

    Written over 1..6 runs rather than one count, so a cap cannot be tuned to
    the one number a test names.
    """
    over = {}
    for count in range(1, 7):
        runs = [f"run_{index:06x}" for index in range(count)]
        first = gate_tree_guard.contended_message(
            runs, [FILLERS["paths"]], FILLERS["command"]
        ).splitlines()[0]
        if len(first) > FIRST_LINE_CHARS:
            over[count] = (len(first), first)

    assert over == {}, f"the opening sentence runs past {FIRST_LINE_CHARS} chars: {over}"


def test_the_contended_verdict_names_no_more_files_than_the_guard_already_does():
    """D4 reuses `_NAMED = 12` rather than arguing a second number."""
    source = (
        OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services" / "gates" / "gate_tree_guard.py"
    ).read_text(encoding="utf-8")

    assert source.count("_NAMED") >= 2, "the contended path must reuse the existing cap"
    assert "= 12" in source


def test_the_unguarded_verdict_says_the_verdict_was_never_checked():
    """D5 / Q5: the 101-char form ships, because a sentence breaking its own rule cannot."""
    text = _rendered(gate_tree_guard.UNGUARDED_MESSAGE)
    first = text.splitlines()[0]

    assert len(first) <= FIRST_LINE_CHARS
    assert "git status" in first
    assert "not checked" in first or "never checked" in first


# -- A5.3: an unmeasured suite does not read as a measured zero -------------------------


def test_the_unmeasured_client_copy_is_not_a_zero(modules):
    """A5.3 / D8. The counted behaviour is in test_suite_skip_report.py; this pins the copy.

    0 jest skips in client/src is the true figure today, which is precisely why
    the two outputs must not be the same string.
    """
    constants = _constants(modules["suite_timing"])
    unmeasured = [text for name, text in constants.items() if "not measured" in text]

    assert unmeasured, "the unmeasured-client wording must be a named constant"
    for text in unmeasured:
        assert "0 client" not in text


# -- A5.1, over the lines the change actually PRINTS ------------------------------------
#
# The enumeration above reads named constants in three modules. Two message
# strings this change adds are inline f-strings outside that set, so the bound
# is asserted over nothing for them. These tests measure what is printed.


def _first_line_budget(label: str, text: str) -> None:
    first = text.splitlines()[0]
    assert len(first) <= FIRST_LINE_CHARS, f"{label} opens with {len(first)} chars: {first!r}"


def test_the_per_site_could_not_run_line_opens_within_the_row():
    """A5.1. The per-site message `unavailable_register._report` emits, read from its owner.

    Rewritten (verify round 2): this first measured a copy of the string the
    implementation used to emit, so it proved nothing about the shipped copy
    and could not pass once the copy changed. It now reads `SITE_MESSAGE` from
    the module that owns it, as its sibling below reads the judge's own return.

    The subject is a COUNT, not a node id — a node id is about 90 characters on
    its own, so a per-record line in this shape cannot open within the row
    (unavailable_register.py:91-95). AC1's content survives on the continuation
    lines, which the last assertion holds the message to.
    """
    record = {
        "nodeid": "tests/test_tmux_reaper.py::test_a_server_whose_test_run_died_is_killed",
        "tool": "tmux",
        "feature": "the tmux transport for detached runs",
    }
    message = unavailable_register.SITE_MESSAGE.format(
        n=1, tool=record["tool"], feature=record["feature"], nodeids=f"  {record['nodeid']}"
    )

    _first_line_budget("unavailable_register per-site line", message)
    first = message.splitlines()[0]
    assert first.startswith("[loregarden tests] ") and " - could not run (" in first
    assert record["tool"] in first and record["feature"] in first
    assert record["nodeid"] in message, "every node id is still named (AC1)"
    assert record["nodeid"] not in first, "...after the opening sentence, not inside it"


def test_the_judge_could_not_run_line_opens_within_the_row(tmp_path, monkeypatch):
    """A5.1. `judge_test_run._judge`'s new runner-exit-69 branch is a message the change adds."""
    judge = _load(OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "judge_test_run.py")
    count = tmp_path / "count.json"
    count.write_text('{"count": 42}', encoding="utf-8")
    monkeypatch.setenv(judge.COUNT_ENV, str(count))

    code, line, _report = judge._judge("pytest", judge.EX_UNAVAILABLE, 0, "")

    assert code == judge.EX_UNAVAILABLE, "this must reach the new 69 branch, not an older one"
    _first_line_budget("judge_test_run could-not-run line", line)


# -- closing the enumeration itself ----------------------------------------------------
#
# The constants convention above cannot see a message that was never promoted to
# a constant, and that is exactly how two strings escaped the bound: the judge's
# runner-exit-69 line and the register's per-site line were both inline
# f-strings. R5's own risk note flagged the drift ("a test that greps for string
# literals will drift... which also forces the messages to BE constants"). These
# two tests are the forcing: one over the surfaces' real stdout, one over the
# source, so a new message cannot be added outside the enumeration.

#: Every prefix a message of this change OPENS with. A line that does not start
#: with one is a continuation (a node id, a path, a per-shard reason), which AC5
#: does not bound — the bound is on the opening sentence of each message.
MESSAGE_OPENERS = ("[loregarden tests]", "::error title=Suite skips::", "tests skipped:")
#: ...and `::warning title=Suite skips::`, which `_openers` adds, kept out of the
#: tuple above only because one of these tests asserts the tuple is non-trivial.
WARNING_OPENER = "::warning title=Suite skips::"

#: Modules whose `print` calls this change introduced, and which must therefore
#: render every message from a module-level constant. `suite_timing.py` is scoped
#: to the functions this change adds: its older subcommands print copy that
#: predates the budget and that no criterion here governs.
PRINTING_MODULES = {
    "server/tests/unavailable_register.py": (),
    ".github/scripts/suite_timing.py": (
        "_skips",
        "_shard_skips",
        "_shard_could_not_run",
        "_client_skips",
        "_server_skips",
    ),
}


def _opening_lines(out: str) -> list[str]:
    """Every line of captured output that STARTS a message, not a continuation."""
    openers = (*MESSAGE_OPENERS, WARNING_OPENER)
    return [line for line in out.splitlines() if line.startswith(openers)]


def test_the_opener_list_is_not_empty_enough_to_pass_everything():
    """Kills a prefix list nothing matches, which would make the two tests below vacuous."""
    assert len(MESSAGE_OPENERS) >= 3


def test_every_message_the_register_prints_opens_within_the_row(monkeypatch, capsys, tmp_path):
    """A5.1 over real stdout, with the longest node id in this suite's own style.

    The per-site line was 178 characters when each record got its own
    `[loregarden tests] …` line. The subject is a count now and the node ids
    follow the opening sentence, which is what keeps AC1's content and AC5's
    bound both true.
    """
    nodeid = (
        "tests/test_print_mode_detached.py::"
        "test_an_agent_gone_before_tmux_named_its_pane_is_still_reported_from_rc"
        "[AgentTransport.TMUX-a-very-long-parametrised-identifier]"
    )
    toolchain.reset_could_not_run()
    for node in (nodeid, "tests/test_sandbox_script.py::test_it"):
        with pytest.raises(Exception):
            toolchain.need_optional_commands(
                node,
                "no-such-ssh-keygen",
                feature="a signing key for the commit-signing guards",
            )
    monkeypatch.setenv(toolchain.EXPECT_ENV, toolchain.EXPECT_DECLARED)
    monkeypatch.delenv(unavailable_register.SIDECAR_ENV, raising=False)

    unavailable_register.pytest_sessionfinish(SimpleNamespace(exitstatus=0), 0)
    out = capsys.readouterr().out
    toolchain.reset_could_not_run()

    assert nodeid in out, "every node id is still named (AC1)"
    opening = _opening_lines(out)
    assert len(opening) == 2, f"a summary and one per-tool message, got {opening}"
    over = {line: len(line) for line in opening if len(line) > FIRST_LINE_CHARS}
    assert over == {}, f"first lines over {FIRST_LINE_CHARS} chars: {over}"


def test_every_message_the_skip_report_prints_opens_within_the_row(tmp_path, capsys, modules):
    """A5.1 over `suite_timing.py skips`' real stdout, on its worst output.

    The worst case is the one that measures longest: an UNKNOWN subset in both
    slots beside an unmeasured client, which is what pushed D7's own one-line
    shape past the row and moved the denominators to a second line.
    """
    timing = modules["suite_timing"]
    root = tmp_path / "dl"
    for shard in range(1, 5):
        directory = root / f"profile-server-{shard}"
        directory.mkdir(parents=True)
        tests = [
            {"nodeid": f"tests/t.py::t{n}", "outcome": "skipped", "metrics": {}} for n in range(9)
        ]
        (directory / timing.SERVER_PROFILE).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "suite": "server",
                    "scope": {"kind": "full", "requested": [], "collected": 9, "measured": 9},
                    "tests": tests,
                }
            )
        )
    # One sidecar only: the subset reads UNKNOWN while the shard count is still
    # legible, which is the shape that prints a total AND the longest first line.
    (root / "profile-server-1" / timing.SIDECAR_FILE).write_text(
        json.dumps({"schema_version": 1, "shard": "1", "of": 4, "total": 0, "records": []})
    )
    (root / "profile-client").mkdir(parents=True)

    timing.main(["skips", "--profiles", str(root)])
    out = capsys.readouterr().out

    assert "UNKNOWN optional host tool" in out and "client not measured" in out
    opening = _opening_lines(out)
    assert len(opening) >= 3, f"a subset warning, a client warning and the total, got {opening}"
    over = {line: len(line) for line in opening if len(line) > FIRST_LINE_CHARS}
    assert over == {}, f"first lines over {FIRST_LINE_CHARS} chars: {over}"


def _printed_arguments(path: Path, functions: tuple[str, ...]) -> list[ast.expr]:
    """Every `print(...)` argument in `path`, scoped to `functions` when given."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: list[ast.AST] = [tree]
    if functions:
        roots = [
            node
            for node in ast.walk(tree)
            if type(node) is ast.FunctionDef and node.name in functions
        ]
        assert len(roots) == len(functions), f"{path}: named functions not all found"
    return [
        argument
        for root in roots
        for node in ast.walk(root)
        if type(node) is ast.Call and type(node.func) is ast.Name and node.func.id == "print"
        for argument in node.args
    ]


def _opens_from_a_name(node: ast.expr) -> bool:
    """Whether this expression's OPENING characters come from a named constant.

    The property AC5 actually needs: the first sentence a person reads is a
    constant the enumeration above can measure. A detail tail appended after it
    is fine, because the bound is on the opening sentence.
    """
    if type(node) is ast.Name:
        return True
    if type(node) is ast.Attribute:
        return True
    if type(node) is ast.Call:
        return _opens_from_a_name(node.func)
    if type(node) is ast.BinOp:
        return _opens_from_a_name(node.left)
    if type(node) is ast.IfExp:
        return _opens_from_a_name(node.body) and _opens_from_a_name(node.orelse)
    if type(node) is ast.JoinedStr:
        # An f-string is acceptable only when it OPENS with an interpolation, so
        # the first characters are the constant's and not a literal nobody listed.
        return bool(node.values) and type(node.values[0]) is ast.FormattedValue
    return False


@pytest.mark.parametrize(("relative", "functions"), sorted(PRINTING_MODULES.items()))
def test_no_message_is_printed_from_a_literal_the_enumeration_cannot_see(relative, functions):
    """The structural half: a message opening with an inline literal is unlistable.

    This is the check that would have caught both escaped strings at the moment
    they were written, rather than at verify.
    """
    path = OWN_CHECKOUT_ROOT / relative
    arguments = _printed_arguments(path, functions)

    assert arguments, f"{path}: no print() found, so this check examined nothing"
    inline = [
        ast.unparse(argument)[:90] for argument in arguments if not _opens_from_a_name(argument)
    ]

    assert inline == [], f"{relative} prints copy that opens with an inline literal: {inline}"


def test_the_judges_added_message_is_a_named_constant_within_the_row():
    """A5.1 for `.lefthook/scripts/judge_test_run.py`, which the three-module set omits.

    Its older siblings on the same surface are 219 and 249 characters and are
    not this change's to fix; the line this change adds is.
    """
    judge = _load(OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "judge_test_run.py")
    rendered = _rendered(judge.COULD_NOT_RUN_LINE)
    first = rendered.splitlines()[0]

    assert len(first) <= FIRST_LINE_CHARS, f"{len(first)} chars: {first!r}"
    assert NEXT_ACT.search(first), "it must say what to do next"


#: The stage keys a live workflow routes through. `inline_block_reason` spends
#: part of `BLOCKING_ISSUE_INLINE_LIMIT` on a pointer naming the stage, so the
#: longest key leaves the opening sentence the least room.
LIVE_STAGE_KEYS = (
    "triage",
    "plan",
    "ui-design",
    "spec",
    "test-design",
    "implement",
    "verify",
    "review",
    "land",
)


def _block_row_messages() -> dict[str, str]:
    """Every message this change writes into `ticket.blocking_issues`.

    Both arities of the contended verdict, because `_subject` composes a
    different opening for one run and for several, and the unguarded message,
    which has no parameters.
    """
    return {
        "contended_message(one run)": gate_tree_guard.contended_message(
            ["run_84c347"],
            ["server/loregarden/services/gates/gate_runner.py", "server/tests/conftest.py"],
            "bash .lefthook/scripts/workspace-gates.sh --repo . --scope worktree",
        ),
        "contended_message(six runs)": gate_tree_guard.contended_message(
            [f"run_abcde{index}" for index in range(6)],
            ["server/tests/conftest.py"],
            "uv run pytest -q",
        ),
        "UNGUARDED_MESSAGE": gate_tree_guard.UNGUARDED_MESSAGE,
    }


@pytest.mark.parametrize("stage_key", LIVE_STAGE_KEYS)
@pytest.mark.parametrize("label", sorted(_block_row_messages()))
def test_a_block_row_message_keeps_its_opening_sentence_through_the_inline_cut(label, stage_key):
    """D1 is about the row, and `blocking_issues` is not what the gate wrote.

    `artifact_service.record_blocking_issue` files a message longer than
    `BLOCKING_ISSUE_INLINE_LIMIT` (200) as an artifact and keeps only its
    opening plus a pointer naming the stage, and that pointer is 75-82
    characters. So the opening sentence's real budget is 118-125, not 140, and
    a first line measured at 140 is not the first line a person reads: the
    contended verdict's "then re-run." — its next act — is cut off the row
    while the constant still measures 125.

    Measured on the real surface at 18e4bbd310 + this branch, driving
    `loregarden/client` against a snapshot: `.attn-text` carried the 197-char
    cut form and showed 105 of it at 1440 CSS px and 7 at 390.
    """
    from loregarden.services.artifact_service import inline_block_reason

    message = _block_row_messages()[label]
    opening = message.splitlines()[0]

    stored = inline_block_reason(message, stage_key)

    assert opening in stored, (
        f"{label} at stage {stage_key!r}: the row loses the end of its opening sentence.\n"
        f"  wrote ({len(opening)} chars): {opening!r}\n"
        f"  row shows:                   {stored!r}"
    )
    assert NEXT_ACT.search(stored.split(" … (")[0]), (
        f"{label} at stage {stage_key!r}: the row no longer says what to do next"
    )


#: The same question asked of the field instead of a hand-kept list.
#: `LIVE_STAGE_KEYS` above is nine names someone typed; every stage a run can
#: actually be dispatched to carries a timeout floor, and that map is written
#: from measured runs rather than from memory. The pointer `inline_block_reason`
#: appends is as long as the stage key inside it, so the LONGEST live key is the
#: only one whose verdict matters — and it is not in the typed list.
FIELD_STAGE_KEYS = tuple(sorted(set(LIVE_STAGE_KEYS) | set(STAGE_TIMEOUT_BUDGETS)))


@pytest.mark.parametrize("stage_key", FIELD_STAGE_KEYS)
@pytest.mark.parametrize("label", sorted(_block_row_messages()))
def test_a_block_row_message_keeps_its_next_act_at_every_live_stage_key(label, stage_key):
    """The budget the opening is held to must come from the longest live key.

    `gate_tree_guard`'s own comment derives its 118-character bound from
    "82 at `test-design`, the longest live stage key". `test-design` is 11
    characters; `domain_consultation` is 19 and is a stage three workflow
    templates route through, with its own timeout floor
    (`stage_timeouts.STAGE_TIMEOUT_BUDGETS`) and its own branch in
    `gate_eval_classify`. At that key the pointer costs 90 characters, the
    opening's budget falls to 110, and the contended verdict's next act —
    "then re-run." — is cut off the one row `.attn-text` shows, which is the
    exact failure D1 and the bound exist to prevent.

    Parametrised over the field's whole key space rather than a sample, so a
    stage key added later is asked the same question.
    """
    from loregarden.services.artifact_service import inline_block_reason

    message = _block_row_messages()[label]
    opening = message.splitlines()[0]

    stored = inline_block_reason(message, stage_key)

    assert opening in stored, (
        f"{label} at stage {stage_key!r}: the row loses the end of its opening sentence.\n"
        f"  wrote ({len(opening)} chars): {opening!r}\n"
        f"  row shows:                   {stored!r}"
    )
    assert NEXT_ACT.search(stored.split(" … (")[0]), (
        f"{label} at stage {stage_key!r}: the row no longer says what to do next"
    )
