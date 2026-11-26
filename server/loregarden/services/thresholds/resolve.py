"""Reading a threshold's live value out of the code, textually (AC7).

Four locator kinds, none of which imports anything:

- ``python:<path>:<SYMBOL>`` — a module-level assignment, read with `ast`. The
  right-hand side may be an int literal or a bounded product/sum of int
  literals, because `MAX_CAPTURE_BYTES = 10 * 1024 * 1024` is a real row and
  `ast.literal_eval` does not evaluate it. Anything else is `NO_CONSTANT` with
  the reason — never `eval`, which would also run whatever else is there.
- ``ts:<path>:<SYMBOL>`` — a `const SYMBOL = <number>` (a FUNCTION-LOCAL one
  included, resolved where it is rather than hoisted, because hoisting is a
  `client/**` edit) or a `--token: <number><unit>` custom property. The unit on
  a CSS token is stripped lexically, which is a different mechanism from the
  row's DECLARED unit conversion and must stay that way: a `px` stripper let
  loose on the `10 MB` row would make it match three different numbers.
- ``sh:<path>:<NAME>`` — both `${NAME:-N}` and `NAME=N`; both forms are in
  `.lefthook/scripts/`.
- ``none:<why>`` — no constant enforces it, and `<why>` is the recorded reason.

Nothing here raises. A resolver that raises takes the whole audit down on one
bad row, and an audit that died reports every count as zero — which reads as a
spotless tree. "Could not read it" and "it is not there" are both
`NO_CONSTANT`, carrying the reason.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain.threshold_enums import ResolutionOutcome

#: How many int literals a right-hand side may combine. `10 * 1024 * 1024` is
#: three; a document's threshold is never an expression tree.
_MAX_ARITHMETIC_TERMS = 6

#: The only operators a threshold's right-hand side may use. `ast` hands back a
#: node union and this is the discriminated subset of it the walk accepts; `eval`
#: is the alternative, and it would run whatever else is on the line.
_ARITHMETIC_OPS = (ast.Add, ast.Sub, ast.Mult)
_ARITHMETIC_OPS_BY_TYPE = {
    ast.Add: lambda left, right: left + right,
    ast.Sub: lambda left, right: left - right,
    ast.Mult: lambda left, right: left * right,
}

#: The largest value a bounded arithmetic walk will return. Past this the row is
#: not a threshold a document quotes, and the guard is what keeps the walk from
#: standing in for `eval`.
_MAX_ARITHMETIC_VALUE = 2**53

#: Units a row may declare, and what one of that unit is worth in the unit the
#: constant itself is written in. Declared, never inferred: a resolver that
#: guessed the magnitude would match `10`, `10240` and `10485760` alike, which
#: is the opposite of what a drift check is for.
UNIT_FACTORS: dict[str, int] = {
    "": 1,
    "b": 1,
    "bytes": 1,
    "kb": 1024,
    "mb": 1024 * 1024,
    "gb": 1024 * 1024 * 1024,
    "chars": 1,
    "characters": 1,
    "ms": 1,
    "s": 1,
    "seconds": 1,
    "minutes": 1,
    "px": 1,
    "rows": 1,
    "items": 1,
    "fields": 1,
    "files": 1,
    "lines": 1,
    "screenshots": 1,
    "reroutes": 1,
    "exit code": 1,
    "count": 1,
}


@dataclass(frozen=True)
class Resolved:
    """What the code says right now, or why that could not be answered."""

    outcome: ResolutionOutcome
    #: The value as the code writes it, in the constant's own unit.
    value: int | None = None
    #: The same value expressed in the row's declared unit, when there is a row.
    value_in_unit: int | None = None
    #: Why, for every outcome that is not `RESOLVED`. Never empty on a failure.
    reason: str = ""


def _no_constant(reason: str) -> Resolved:
    return Resolved(outcome=ResolutionOutcome.NO_CONSTANT, reason=reason)


def _read(path: Path) -> tuple[str, str]:
    """``(text, reason)`` — exactly one of them is empty.

    Deliberately uncached: the resolver is called inside tests that rewrite the
    same path, and a cache would answer with the previous tree.
    """
    try:
        return path.read_text(encoding="utf-8"), ""
    except FileNotFoundError:
        return "", f"{path} does not exist"
    except (OSError, UnicodeDecodeError) as exc:
        return "", f"{path} could not be read: {exc}"


def _arithmetic(node: ast.expr, budget: list[int]) -> int | None:
    """An int literal, or a bounded product/sum/difference of int literals."""
    budget[0] -= 1
    if budget[0] < 0:
        return None
    if isinstance(node, ast.Constant):  # py-org: allow-isinstance - an ast node union
        value = node.value
        # A bool is an int in Python and a threshold is not a flag.
        return value if type(value) is int else None  # noqa: E721
    if not isinstance(node, ast.BinOp):  # py-org: allow-isinstance - an ast node union
        return None
    if not isinstance(node.op, _ARITHMETIC_OPS):  # py-org: allow-isinstance - an ast node union
        return None
    left = _arithmetic(node.left, budget)
    right = _arithmetic(node.right, budget)
    if left is None or right is None:
        return None
    combined = _ARITHMETIC_OPS_BY_TYPE[type(node.op)](left, right)
    return combined if abs(combined) <= _MAX_ARITHMETIC_VALUE else None


def _resolve_python(root: Path, rel: str, symbol: str) -> Resolved:
    text, reason = _read(root / rel)
    if reason:
        return _no_constant(reason)
    try:
        module = ast.parse(text)
    except SyntaxError as exc:
        return _no_constant(f"{rel} does not parse: {exc}")
    # The module body only: `ast.walk` would resolve an assignment inside a
    # class or a function, which is a different constant with the same name.
    found: ast.expr | None = None
    for statement in module.body:
        targets: list[ast.expr] = []
        if isinstance(statement, ast.Assign):  # py-org: allow-isinstance - an ast node union
            targets = list(statement.targets)
        elif isinstance(statement, ast.AnnAssign):  # py-org: allow-isinstance - ast nodes
            targets = [statement.target]
        names = [
            t.id
            for t in targets
            if isinstance(t, ast.Name)  # py-org: allow-isinstance - an ast node union
        ]
        if symbol in names and statement.value is not None:
            found = statement.value
    if found is None:
        return _no_constant(f"{rel} declares no module-level {symbol}")
    resolved = _arithmetic(found, [_MAX_ARITHMETIC_TERMS])
    if resolved is None:
        return _no_constant(
            f"{rel}:{symbol} is not an int literal or a bounded sum/product of them "
            f"({ast.dump(found)[:60]})"
        )
    return Resolved(outcome=ResolutionOutcome.RESOLVED, value=resolved, value_in_unit=resolved)


#: `//` to end of line, and `/* … */`, removed before a declaration is matched.
#: A commented-out `const CAP = 9999` must not resolve as the live one.
_JS_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def _resolve_ts(root: Path, rel: str, symbol: str) -> Resolved:
    text, reason = _read(root / rel)
    if reason:
        return _no_constant(reason)
    stripped = _JS_LINE_COMMENT_RE.sub("", _BLOCK_COMMENT_RE.sub("", text))
    if symbol.startswith("--"):
        # A CSS custom property. The unit is stripped lexically here; see the
        # module docstring on why that is not the row's declared unit.
        pattern = re.compile(rf"{re.escape(symbol)}(?![\w-])\s*:\s*(-?\d+)[a-z%]*\s*[;}}]")
        kind = "custom property"
    else:
        pattern = re.compile(
            rf"(?:const|let|var)\s+{re.escape(symbol)}(?![\w$])"
            r"(?:\s*:\s*[^=;]+)?\s*=\s*(-?\d+)\b"
        )
        kind = "const"
    matches = pattern.findall(stripped)
    if not matches:
        return _no_constant(f"{rel} declares no {kind} {symbol}")
    value = int(matches[-1])
    return Resolved(outcome=ResolutionOutcome.RESOLVED, value=value, value_in_unit=value)


_SH_COMMENT_RE = re.compile(r"(?<!\$)#[^\n]*")


def _resolve_sh(root: Path, rel: str, symbol: str) -> Resolved:
    text, reason = _read(root / rel)
    if reason:
        return _no_constant(reason)
    stripped = _SH_COMMENT_RE.sub("", text)
    name = re.escape(symbol)
    default_form = re.search(rf"\$\{{{name}:-\s*(-?\d+)\s*\}}", stripped)
    if default_form:
        value = int(default_form.group(1))
        return Resolved(outcome=ResolutionOutcome.RESOLVED, value=value, value_in_unit=value)
    assignment = re.findall(
        rf"(?:^|[\s;(])({name})=[\"']?(-?\d+)[\"']?(?:$|[\s;)])", stripped, re.M
    )
    if assignment:
        value = int(assignment[-1][1])
        return Resolved(outcome=ResolutionOutcome.RESOLVED, value=value, value_in_unit=value)
    return _no_constant(f"{rel} sets no {symbol} in either `${{{symbol}:-N}}` or `{symbol}=N` form")


_RESOLVERS = {"python": _resolve_python, "ts": _resolve_ts, "sh": _resolve_sh}


def resolve_locator(repo_root: Path, locator: str) -> Resolved:
    """What the code at ``repo_root`` says for ``locator``, or why it does not."""
    kind, _, tail = locator.partition(":")
    if not kind or not tail.strip():
        return _no_constant(f"{locator!r} is not a locator (expected `kind:…`)")
    if kind == "none":
        return Resolved(outcome=ResolutionOutcome.UNENFORCED, reason=tail.strip())
    resolver = _RESOLVERS.get(kind)
    if resolver is None:
        return _no_constant(
            f"{locator!r} names locator kind {kind!r}, which is not one of "
            f"{', '.join(sorted(_RESOLVERS))} or none"
        )
    rel, _, symbol = tail.partition(":")
    if not rel.strip() or not symbol.strip():
        return _no_constant(f"{locator!r} names no path and symbol")
    return resolver(Path(repo_root), rel.strip(), symbol.strip())


def value_in_declared_unit(value: int, unit: str) -> int | None:
    """``value`` expressed in ``unit``, or None when the unit does not divide it."""
    factor = UNIT_FACTORS.get(unit.strip().lower())
    if factor is None or factor <= 0:
        return None
    if value % factor:
        return None
    return value // factor


def quoted_number(value_display: str) -> int | None:
    """The number a row displays, or None when it displays no single number."""
    digits = re.findall(r"-?\d[\d,_]*", value_display)
    if len(digits) != 1:
        return None
    return int(digits[0].replace(",", "").replace("_", ""))


def resolve_row(repo_root: Path, spec) -> Resolved:
    """Resolve a registry row, comparing its displayed value through its unit.

    `spec` is a `registry.ThresholdSpec`; it is not imported here because the
    registry imports this module.
    """
    resolved = resolve_locator(repo_root, spec.locator)
    if resolved.outcome is not ResolutionOutcome.RESOLVED or resolved.value is None:
        return resolved
    in_unit = value_in_declared_unit(resolved.value, spec.unit)
    if in_unit is None:
        return Resolved(
            outcome=ResolutionOutcome.MISMATCHED,
            value=resolved.value,
            reason=(
                f"{spec.key} declares unit {spec.unit!r}, which does not divide the live "
                f"value {resolved.value}"
            ),
        )
    quoted = quoted_number(spec.value_display)
    if quoted is not None and quoted != in_unit:
        return Resolved(
            outcome=ResolutionOutcome.MISMATCHED,
            value=resolved.value,
            value_in_unit=in_unit,
            reason=(
                f"{spec.key} displays {spec.value_display!r}; the code says {in_unit} "
                f"{spec.unit}".rstrip()
            ),
        )
    return Resolved(outcome=ResolutionOutcome.RESOLVED, value=resolved.value, value_in_unit=in_unit)


__all__ = [
    "Resolved",
    "UNIT_FACTORS",
    "quoted_number",
    "resolve_locator",
    "resolve_row",
    "value_in_declared_unit",
]
