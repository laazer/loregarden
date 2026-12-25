#!/usr/bin/env python3
"""A PR that fixes a bad state says how it covers the whole state, not just one row.

A fix has four jobs: repair rows already in the state, catch rows that enter it
anyway, prevent entry, and leave a learning. Most fixes here did the third and
sometimes the first. The sweeps that did the second could not tell a guard
failing from a guard working (`server/loregarden/services/invariants.py`).

A PR whose title is a conventional `fix` (`fix:`, `fix(scope):`, `fix!:`), or
whose description already carries the section, must have a "Fix coverage"
section with:

- **Existing:** how rows already in the state were found and repaired, or how
  you checked there are none (a query and its count);
- **Re-entry:** the registered invariant that catches the state coming back,
  in backticks (`every_block_is_settled`), or `no detector: <reason>`;
- **Prevention:** the test proving the state cannot be entered, as
  `path/to/test_file.py::test_name`, or for a jest test
  `client/src/.../__tests__/file.test.ts::"its exact name"`;
- **Learning:** why the state was reachable, as a rule the next change can use;

or `**Not a state bug:** <reason>` for a fix that leaves no state behind (a
crash, a wrong label, a typo).

A tree PR's section holds one `####` block per ticket; each is checked alone.
Unlike the UX section, two answers are checked against the checkout: the
invariant must be registered and the test must exist. The rest it cannot check
are true; that is the reviewer's job, as with `silent-ok:`.

A pytest test is an identifier, so `path::name` finds its `def`. A jest test is
named by a string, so its reference quotes the string and the check finds an
`it(...)`/`test(...)` whose first argument is that string literally. A name
built at runtime (a template literal with `${...}`, an `.each` table) cannot be
found that way, and a reference to one fails rather than passing unchecked;
so does one to a skipped or todo test, and one to a file outside `__tests__`,
which jest's `testMatch` does not collect. A test skipped by an enclosing
`describe.skip` is not detected, as a pytest `skip` mark is not.

    pr_fix_coverage_check.py --title TITLE --body BODY_FILE [--root REPO]

Standard library only, Python 3.9: the precheck hook loads this under the
system `python3`.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

# The accepted shape of a Prevention reference is repo vocabulary owned by neither
# this check nor the record tool, so both read it from one sibling module
# (lg-carry-product-1384). Loaded by file path in four places and copied into a
# synthetic repository by one test, so the sibling is resolved from this file and
# never from `--root`. `sys.path` is restored after the import: a permanent entry
# would make every other module in this directory importable by bare name for the
# rest of the process.
_HERE = str(Path(__file__).resolve().parent)
_HERE_WAS_ON_PATH = _HERE in sys.path
if not _HERE_WAS_ON_PATH:
    sys.path.insert(0, _HERE)
try:
    from body_fields import field_pattern  # noqa: E402
    from fix_coverage_refs import (  # noqa: E402
        JEST_TEST_REF,
        JEST_UNQUOTED_REF,
        PREVENTION_SHAPE,
        PY_TEST_REF,
    )
finally:
    if not _HERE_WAS_ON_PATH:
        sys.path.remove(_HERE)

FIELDS = ("Existing", "Re-entry", "Prevention", "Learning")
WAIVER = "not a state bug"
NO_DETECTOR = "no detector:"
MIN_ANSWER = 10
MIN_WAIVER = 20
REGISTRY = Path("server") / "loregarden" / "services" / "invariant_registry.py"

_FIX_TITLE = re.compile(r"^fix(\([^)]*\))?!?:", re.IGNORECASE)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_SECTION = re.compile(r"^#{2,3}\s*Fix coverage\s*$", re.IGNORECASE | re.MULTILINE)
_NEXT_HEADING = re.compile(r"^#{1,3}\s", re.MULTILINE)
_BLOCK = re.compile(r"^####\s+(?P<name>.+)$", re.MULTILINE)
#: A field's value runs from its label to the NEXT field label in this gate's own
#: closed set, or the end of the block — the one parser both gates read
#: (`body_fields.py`), so an answer in indented sub-bullets stays one value and a
#: bold sub-bullet such as `  - **unit:** a/test_a.py::test_a` does not truncate it.
_FIELD = field_pattern((*FIELDS, WAIVER))
_BACKTICKED = re.compile(r"`([a-z][a-z0-9_]*)`")
#: `it("name"`, `test.concurrent('name'`, `xit(\`name\``: the call and its first argument.
_JEST_CALL = re.compile(
    r"(?<![\w.$])(?P<fn>[xf]?it|[xf]?test)(?P<mods>(?:\.\w+)*)\s*\(\s*"
    r"(?P<quote>[\"'`])(?P<name>(?:\\.|(?!(?P=quote)).)*?)(?P=quote)",
    re.DOTALL,
)
_JEST_EACH = re.compile(r"(?<![\w.$])[xf]?(?:it|test)(?:\.\w+)*\.each\b")
_JEST_SKIPPED_MODS = {"skip", "todo"}
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)


def is_fix_title(title: str) -> bool:
    return bool(_FIX_TITLE.match(title.strip()))


def _section(body: str) -> str | None:
    text = _COMMENT.sub("", body)
    start = _SECTION.search(text)
    if start is None:
        return None
    rest = text[start.end() :]
    end = _NEXT_HEADING.search(rest)
    return rest[: end.start()] if end else rest


def _blocks(section: str) -> list[tuple[str, str]]:
    """(label, text) per `####` ticket block, or the whole section as one."""
    heads = list(_BLOCK.finditer(section))
    if not heads:
        return [("", section)]
    blocks = []
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(section)
        blocks.append((head["name"].strip(), section[head.end() : end]))
    return blocks


def _answered(value: str, minimum: int) -> bool:
    value = value.strip()
    return len(value) >= minimum and not value.startswith("<")


def _invariant_names(tree: ast.Module) -> set[str]:
    """Every `name=` a module passes to `Invariant(...)`."""
    names = set()
    for node in ast.walk(tree):
        if (
            node.__class__ is ast.Call
            and node.func.__class__ is ast.Name
            and node.func.id == "Invariant"
        ):
            for keyword in node.keywords:
                if keyword.arg == "name" and keyword.value.__class__ is ast.Constant:
                    names.add(str(keyword.value.value))
    return names


def _imported_invariant_modules(root: Path, tree: ast.Module) -> list[Path]:
    """Modules the registry imports constants from — where split-out invariants live.

    `invariant_registry` sits at its line cap, so families of invariants are
    defined in sibling modules (`scope_invariants`, …) and imported as
    upper-case constants. Those are registered too, and this check must see them.
    """
    modules = []
    for node in ast.walk(tree):
        if node.__class__ is not ast.ImportFrom or not node.module:
            continue
        if not any(alias.name.isupper() for alias in node.names):
            continue
        path = root / Path(*node.module.split(".")).with_suffix(".py")
        if path.is_file():
            modules.append(path)
    return modules


def invariant_source_paths(root: Path) -> list[str]:
    """Every file `registered_invariants` reads, repo-relative, registry first.

    The selection answer, for whoever has to decide which changed files can
    break a Re-entry reference: a rename in one of the imported modules
    de-registers an invariant exactly as an edit to the registry does, and
    `loregarden.services.fix_coverage_pointers` used to guess that set from the
    file name — which exempted the 35 of ~95 live modules whose name carries no
    `invariant` (`block_cause.py`, `stranded_resolver_pins.py`, ...).
    """
    path = root / REGISTRY
    if not path.is_file():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        REGISTRY.as_posix(),
        *(
            module.relative_to(root).as_posix()
            for module in _imported_invariant_modules(root / "server", tree)
        ),
    ]


def registered_invariants(root: Path) -> set[str]:
    """Every invariant the registry schedules, read without importing it."""
    names: set[str] = set()
    for relpath in invariant_source_paths(root):
        names |= _invariant_names(ast.parse((root / relpath).read_text(encoding="utf-8")))
    return names


def _test_exists(root: Path, path: str, name: str) -> bool:
    file = root / path
    if not file.is_file():
        return False
    pattern = re.compile(rf"^\s*(async\s+)?def\s+{re.escape(name)}\s*\(", re.MULTILINE)
    return bool(pattern.search(file.read_text(encoding="utf-8")))


def _jest_tests(source: str) -> tuple[dict[str, bool], int]:
    """({literal name: runs}, count of names built at runtime) for the jest calls in a file."""
    literal: dict[str, bool] = {}
    runtime = len(_JEST_EACH.findall(source))
    for call in _JEST_CALL.finditer(source):
        if call["quote"] == "`" and "${" in call["name"]:
            runtime += 1
            continue
        mods = set(call["mods"].split(".")[1:])
        runs = not call["fn"].startswith("x") and not mods & _JEST_SKIPPED_MODS
        name = _ESCAPE.sub(r"\1", call["name"])
        literal[name] = literal.get(name, False) or runs
    return literal, runtime


def _jest_problem(root: Path, path: str, name: str) -> tuple[bool, str | None]:
    """(missing, unverifiable): a reference that names nothing, or one no checkout can confirm."""
    ref = f'{path}::"{name}"'
    if "/__tests__/" not in f"/{path}":
        return False, (
            f"'Prevention' names {ref}, which is outside a __tests__ directory, so jest's "
            "testMatch never runs it."
        )
    file = root / path
    if not file.is_file():
        return True, None
    literal, runtime = _jest_tests(file.read_text(encoding="utf-8"))
    runs = literal.get(_ESCAPE.sub(r"\1", name))
    if runs is None:
        if runtime:
            return False, (
                f"'Prevention' names {ref}, and {path} has no test with that literal name; its "
                f"{runtime} test(s) named at runtime (a template literal with ${{...}}, or .each) "
                "cannot be verified against the checkout. Name the prevention test literally."
            )
        return True, None
    if not runs:
        return False, f"'Prevention' names {ref}, which is skipped (.skip, .todo or x-prefixed)."
    return False, None


def _reentry_problem(value: str, invariants: set[str]) -> str | None:
    if value.strip().lower().startswith(NO_DETECTOR):
        reason = value.strip()[len(NO_DETECTOR) :]
        if _answered(reason, MIN_WAIVER):
            return None
        return f"'Re-entry: {NO_DETECTOR}' needs a real reason ({MIN_WAIVER}+ characters)."
    named = _BACKTICKED.findall(value)
    if not named:
        return (
            "'Re-entry' names no invariant: put its registered name in backticks, "
            f"or write '{NO_DETECTOR} <reason>'."
        )
    unknown = [name for name in named if name not in invariants]
    if len(unknown) == len(named):
        return (
            f"'Re-entry' names {', '.join(f'`{n}`' for n in named)}, which is not registered in "
            f"{REGISTRY}. Register the invariant there, or fix the name."
        )
    return None


def _prevention_problems(value: str, root: Path) -> list[str]:
    python = list(PY_TEST_REF.finditer(value))
    jest = list(JEST_TEST_REF.finditer(value))
    if not python and not jest:
        unquoted = JEST_UNQUOTED_REF.search(value)
        if unquoted:
            return [
                f"'Prevention' names a test in {unquoted['path']} without quoting it: give it as "
                f'`{unquoted["path"]}::"the exact name passed to it()/test()"`.'
            ]
        return [f"'Prevention' names no test: give it {PREVENTION_SHAPE}."]
    missing = [
        f"{m['path']}::{m['name']}" for m in python if not _test_exists(root, m["path"], m["name"])
    ]
    unverifiable = []
    for m in jest:
        absent, problem = _jest_problem(root, m["path"], m["name"])
        if absent:
            missing.append(f'{m["path"]}::"{m["name"]}"')
        if problem:
            unverifiable.append(problem)
    if missing:
        # Every missing reference is reported, not only the case where all of them are:
        # one real test beside an absent one used to silence the absent one entirely. The
        # unverifiable problems come too — a jest reference can be both absent and unreadable.
        return [
            f"'Prevention' names {', '.join(missing)}, which does not exist in this checkout."
        ] + unverifiable
    return unverifiable


def _block_problems(text: str, root: Path, invariants: set[str]) -> list[str]:
    fields = {m["name"].strip().lower(): m["value"] for m in _FIELD.finditer(text)}
    waiver = fields.get(WAIVER)
    if waiver is not None:
        if _answered(waiver, MIN_WAIVER):
            return []
        return [f"'Not a state bug' needs a real reason ({MIN_WAIVER}+ characters)."]
    found = []
    for field in FIELDS:
        value = fields.get(field.lower())
        if value is None or not _answered(value, MIN_ANSWER):
            found.append(f"'{field}' is missing or still the template placeholder.")
    reentry = fields.get("re-entry", "")
    if _answered(reentry, MIN_ANSWER):
        problem = _reentry_problem(reentry, invariants)
        if problem:
            found.append(problem)
    prevention = fields.get("prevention", "")
    if _answered(prevention, MIN_ANSWER):
        found += _prevention_problems(prevention, root)
    return found


def problems(title: str, body: str, root: Path) -> list[str]:
    """What is missing, or [] when the PR passes."""
    section = _section(body)
    if section is None:
        if is_fix_title(title):
            return [
                f"This PR is titled as a fix ({title.strip()!r}) and has no '## Fix coverage' section."
            ]
        return []
    invariants = registered_invariants(root)
    found = []
    for label, text in _blocks(section):
        prefix = f"{label}: " if label else ""
        found += [prefix + problem for problem in _block_problems(text, root, invariants)]
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--title", required=True)
    parser.add_argument("--body", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    found = problems(args.title, args.body.read_text(encoding="utf-8"), args.root)
    if not found:
        print("PR fix coverage: ok")
        return 0
    for problem in found:
        print(f"::error::{problem}")
    print(
        "\nFill in the 'Fix coverage' section (see .github/pull_request_template.md and "
        "CLAUDE.md 'Fixing a bad state'), or '**Not a state bug:** <reason>'."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
