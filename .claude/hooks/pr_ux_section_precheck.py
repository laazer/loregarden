#!/usr/bin/env python3
"""PreToolUse/Bash: run the PR description checks before `gh pr create` does.

Two checks, both CI-only until this runs them: "PR UX section"
(`pr_ux_section_check.py`) and "PR fix coverage" (`pr_fix_coverage_check.py`).
The file keeps its first check's name because `pr_duplicate_work_precheck`
loads it by that name.

The check (`.github/scripts/pr_ux_section_check.py`) runs only in CI, after the
PR exists, and agents create PRs with `--body`/`--body-file`, which skips the
template that would have shown them the section. Its first run failed on 21 of
74 PR branches in its first eight days. This runs the same `problems()` on the
body about to be sent and the branch's changed files, and denies the command
with the check's own message, so the section is written before the PR opens.

Covers `gh pr create` and `gh pr edit` with a body. A `--body-file` path in a
shell variable is resolved when the same command sets it to a plain value or the
environment holds it, and refused otherwise, since the caller can pass the path
itself. A body the hook cannot read any other way (`--fill`, `--web`, a
`--body "$(...)"` substitution, a missing file) is not blocked: the agent is
told the precheck did not run and CI will check.

Standard library only, Python 3.9: hooks run under the system `python3`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from types import ModuleType

_CHECK = Path(".github") / "scripts" / "pr_ux_section_check.py"
_FIX_CHECK = Path(".github") / "scripts" / "pr_fix_coverage_check.py"
_GH_PR = re.compile(r"\bgh\s+pr\s+(create|edit)\b")
_CD = re.compile(r"(?:^|[;&|\s])cd\s+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\2[ \t]*(?:\n|$)", re.DOTALL)
#: An assignment standing as its own word, unlike `--flag=value`.
_ASSIGNMENT = re.compile(
    r"(?:^|[;&|(\s])([A-Za-z_]\w*)=(\"[^\"]*\"|'[^']*'|[^\s;&|()]*)", re.MULTILINE
)
_VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_STOP = {"&&", "||", ";", "|", "<", "<<", ">", ">>", "&", "\n"}
#: shlex's own punctuation, plus a newline: outside quotes it ends the command.
_PUNCTUATION = "();<>|&\n"


class Unreadable(Exception):
    """The body the command would send cannot be known before it runs."""


class NeedsLiteral(Exception):
    """The body is in a shell variable this cannot read; the command can name it outright."""


def _emit(decision: str | None, message: str) -> None:
    output = {"hookEventName": "PreToolUse"}
    if decision is None:
        output["additionalContext"] = message
    else:
        output["permissionDecision"] = decision
        output["permissionDecisionReason"] = message
    print(json.dumps({"hookSpecificOutput": output}))


def _gh_args(command: str, match: re.Match) -> list[str]:
    """The `gh pr …` invocation's own arguments, up to the first shell operator.

    A quoted body may span lines; an unquoted newline ends the command.
    """
    lexer = shlex.shlex(command[match.start() :], posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    args: list[str] = []
    for token in lexer:
        if token in _STOP:
            break
        args.append(token)
    return args[3:]  # drop "gh pr create"


def _option(args: list[str], *names: str) -> str | None:
    for i, arg in enumerate(args):
        for name in names:
            if arg == name and i + 1 < len(args):
                return args[i + 1]
            if name.startswith("--") and arg.startswith(name + "="):
                return arg[len(name) + 1 :]
    return None


def _workdir(command: str, match: re.Match, cwd: Path) -> Path:
    """The directory `gh` runs in: the session's, after any `cd` before it."""
    found = _CD.findall(command[: match.start()])
    if not found:
        return cwd
    target = Path(os.path.expanduser(found[-1].strip("'\"")))
    return target if target.is_absolute() else cwd / target


def _variables(command: str) -> dict[str, str | None]:
    """What each `NAME=value` in the command sets; None for a value only the shell knows.

    A name set twice is None too: guessing which value reaches `gh` is worse
    than asking for the path.
    """
    values: dict[str, str | None] = {}
    for name, raw in _ASSIGNMENT.findall(command):
        literal = raw.startswith("'")
        value = raw[1:-1] if raw[:1] in ("'", '"') else raw
        if not literal:
            value = _expand(value, values)
        known = name not in values and (literal or not ("$" in value or "`" in value))
        values[name] = value if known else None
    return values


def _expand(text: str, values: dict[str, str | None]) -> str:
    """`text` with each variable it can know filled in; the rest stay `$NAME`."""

    def replace(match: re.Match) -> str:
        name = match.group(1) or match.group(2)
        value = values[name] if name in values else os.environ.get(name)
        return match.group(0) if value is None else value

    return _VARIABLE.sub(replace, text)


def _resolve_path(path: str, command: str) -> str:
    """`--body-file`'s path with its variables filled in, or `NeedsLiteral` when one cannot be.

    It used to look for a file named `$B`, find none, and let the command
    through unchecked.
    """
    if "$(" in path or "`" in path:
        raise NeedsLiteral(path)
    resolved = _expand(path, _variables(command))
    if "$" in resolved:
        raise NeedsLiteral(path)
    return resolved


def _body(command: str, match: re.Match, args: list[str], workdir: Path) -> str | None:
    """The description the command sends; None when it sends none (an edit of other fields)."""
    if any(flag in args for flag in ("--fill", "--fill-first", "--fill-verbose", "--web", "-w")):
        raise Unreadable("the body comes from --fill or the browser")
    inline = _option(args, "--body", "-b")
    path = _option(args, "--body-file", "-F")
    if inline is None and path is None:
        if match.group(1) == "create":
            raise Unreadable("no --body or --body-file was given")
        return None
    if inline is not None:
        if "$(" in inline or "`" in inline:
            raise Unreadable("the body is built by a shell substitution")
        return inline
    if path == "-":
        heredoc = _HEREDOC.search(command, match.end())
        if heredoc is None:
            raise Unreadable("the body is read from stdin, not a heredoc in the command")
        return heredoc.group(3)
    file = Path(os.path.expanduser(_resolve_path(path or "", command[: match.start()])))
    file = file if file.is_absolute() else workdir / file
    try:
        return file.read_text(encoding="utf-8")
    except OSError as exc:
        raise Unreadable(f"could not read {file}: {exc.strerror}") from exc


def _git(workdir: Path, *args: str) -> str:
    # GIT_DIR beats cwd; a hook inherits whatever the session exported.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    try:
        result = subprocess.run(
            ["git", *args], cwd=workdir, env=env, capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable(f"`git {' '.join(args)}` did not run: {exc}") from exc
    if result.returncode != 0:
        raise Unreadable(f"`git {' '.join(args)}` failed: {result.stderr.strip()[:200]}")
    return result.stdout.strip()


def _changed(workdir: Path, args: list[str]) -> list[str]:
    base = _option(args, "--base", "-B") or "main"
    for ref in (f"origin/{base}", base):
        try:
            _git(workdir, "rev-parse", "--verify", "--quiet", ref)
        except Unreadable:
            continue  # silent-ok: tries the next spelling; none resolving raises below
        return [p for p in _git(workdir, "diff", "--name-only", f"{ref}...HEAD").splitlines() if p]
    raise Unreadable(f"base branch {base!r} is not known locally")


def _load_check(root: Path, relative: Path = _CHECK) -> ModuleType | None:
    script = root / relative
    if not script.is_file():
        return None
    spec = importlib.util.spec_from_file_location(relative.stem, script)
    if spec is None or spec.loader is None:
        raise Unreadable(f"could not load {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_ux_check(root: Path) -> ModuleType | None:
    """The UX-section check, or `Unreadable` when it cannot import its own siblings.

    The same version skew `_load_fix_check` covers: this check reads the shared
    field parser from `body_fields.py` (lg-carry-product-3286), so a checkout
    whose `.github/scripts/` predates that module raises `ImportError` from the
    check's module body. A skew is a note, not a broken repository; nothing
    broader is caught, for the reason stated below.
    """
    try:
        return _load_check(root)
    except ImportError as exc:
        raise Unreadable(f"{_CHECK} cannot import what it needs: {exc}") from exc


def _load_fix_check(root: Path) -> ModuleType | None:
    """The fix coverage check, or `Unreadable` when it cannot import its own siblings.

    The hook is plugin-dispatched, so this file and the repository's
    `.github/scripts/` are versioned independently: a checkout whose check script
    expects a sibling module it does not carry raises `ImportError` from its module
    body (lg-carry-product-1384). That is a version skew, not a broken repository,
    so it degrades to a note. Nothing broader is caught: a check script that fails
    any other way — a syntax error, a failing module body, a missing third-party
    import — must not be reported as a skew, because a hook that calls every
    failure a skew reports none of them.
    """
    try:
        return _load_check(root, _FIX_CHECK)
    except ImportError as exc:
        raise Unreadable(f"{_FIX_CHECK} cannot import what it needs: {exc}") from exc


def _fix_coverage_problems(root: Path, args: list[str], body: str) -> tuple[list[str], str]:
    """(findings, the accepted Prevention shape) for the fix coverage check.

    ([], "") where this checkout has no such check. The shape is read off the
    check module rather than worded here, so this hint cannot teach a spelling
    the check refuses the way its python-only `path::test_name` did
    (lg-carry-product-1384). A check predating that shared shape has no such
    attribute, and the shape is read as a mapping lookup rather than an attribute
    so the absence is a value this can report instead of an `AttributeError` that
    stopped the whole precheck.

    The title comes from `--title`; an edit that sends none can only be checked
    on a section it already carries, which is also what CI checks it on unless
    the PR's existing title is a fix.
    """
    check = _load_fix_check(root)
    if check is None:
        return [], ""
    shape = vars(check).get("PREVENTION_SHAPE")
    if shape is None:
        raise Unreadable(
            f"{_FIX_CHECK} declares no PREVENTION_SHAPE, so it is from a different "
            "checkout than this hook"
        )
    found = check.problems(_option(args, "--title", "-t") or "", body, root)
    return found, shape


def _did_not_run(exc: Exception) -> str:
    """The note for a check this hook could not run, naming what stopped it."""
    return (
        f"The PR description precheck did not run ({exc}). If this PR touches "
        "client/src/pages or client/src/components, its description needs a "
        "'## User-facing surfaces' section (Question, Action, Real data with a number; "
        "see .github/pull_request_template.md) or the 'PR UX section' CI check fails. "
        "If its title is a fix, it needs a '## Fix coverage' section (Existing, Re-entry, "
        "Prevention, Learning) or the 'PR fix coverage' CI check fails."
    )


def _messages(
    found: list[str], fix_found: list[str], prevention_shape: str, note: str | None
) -> list[str]:
    """What the agent is told: each half's findings, plus a note for a half that could
    not run."""
    messages = []
    if found:
        messages.append(
            "The 'PR UX section' CI check would fail on this description:\n- "
            + "\n- ".join(found)
            + "\n\nAdd a '## User-facing surfaces' section with **Question:**, **Action:** and "
            "**Real data:** (a measured number from `task sandbox`, or `task sandbox -- --seeded`), "
            "or **No user-visible change:** <reason>. Template: .github/pull_request_template.md."
        )
    if fix_found:
        messages.append(
            "The 'PR fix coverage' CI check would fail on this description:\n- "
            + "\n- ".join(fix_found)
            + "\n\nAdd a '## Fix coverage' section with **Existing:**, **Re-entry:** (a "
            "registered invariant in backticks), **Prevention:** (a test, "
            f"{prevention_shape}) and **Learning:**, or **Not a state bug:** <reason>. "
            "See CLAUDE.md 'Fixing a bad state'."
        )
    if note is not None:
        messages.append(note)
    return messages


def decide(payload: dict) -> tuple[str | None, str] | None:
    """(decision, message) for a command this hook has something to say about.

    decision is "deny", or None to pass the message to the agent and let the
    command run.
    """
    command = (payload.get("tool_input") or {}).get("command") or ""
    match = _GH_PR.search(command)
    if match is None:
        return None
    workdir = _workdir(command, match, Path(payload.get("cwd") or os.getcwd()))
    try:
        root = Path(_git(workdir, "rev-parse", "--show-toplevel"))
        # Before the body is read: a repository without the check (the plugin
        # runs this hook everywhere) gets no note about a check it never had.
        check = _load_ux_check(root)
        if check is None:
            return None
        args = _gh_args(command, match)
        body = _body(command, match, args, workdir)
        if body is None:
            return None
        found = check.problems(body, _changed(workdir, args))
    except NeedsLiteral as exc:
        return "deny", (
            f"The PR description precheck cannot read `{exc}`: it is a shell variable or "
            "substitution this command does not set to a plain value. Pass --body-file the "
            "literal path so the description is checked before the PR opens."
        )
    except (Unreadable, ValueError) as exc:  # ValueError: shlex on unbalanced quotes
        return None, _did_not_run(exc)
    # The fix coverage half is guarded alone. Both halves used to share the `try`
    # above, so a check script this hook could not read discarded the 'PR UX
    # section' half's findings too and let the command through entirely unchecked
    # (lg-carry-product-1384).
    note = None
    try:
        fix_found, prevention_shape = _fix_coverage_problems(root, args, body)
    except Unreadable as exc:
        fix_found, prevention_shape, note = [], "", _did_not_run(exc)
    messages = _messages(found, fix_found, prevention_shape, note)
    if not messages:
        return None
    if found or fix_found:
        return "deny", "\n\n".join(messages)
    # Nothing to deny: the note is all there is, and the agent still needs it.
    return None, "\n\n".join(messages)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:  # py-silent: allow - _emit() reports this to the user
        _emit(
            None, "The PR description precheck could not read its hook input; CI will still check."
        )
        return 0
    verdict = decide(payload)
    if verdict is not None:
        _emit(*verdict)
    return 0


if __name__ == "__main__":
    sys.exit(main())
