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

import importlib.util
import re
from pathlib import Path
from string import Formatter
from types import ModuleType

import pytest
from loregarden.services.gates import gate_tree_guard
from tests import unavailable_register
from tests.repo_paths import REPO_ROOT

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

SCRIPTS = REPO_ROOT / ".github" / "scripts"


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def test_the_contended_verdict_names_no_more_files_than_the_guard_already_does():
    """D4 reuses `_NAMED = 12` rather than arguing a second number."""
    source = (
        REPO_ROOT / "server" / "loregarden" / "services" / "gates" / "gate_tree_guard.py"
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
