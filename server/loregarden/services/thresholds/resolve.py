"""Reading a threshold's live value out of the code, textually (AC7).

Five locator kinds, none of which imports anything:

- ``python:<path>:<SYMBOL>`` — a module-level assignment, read with `ast`. The
  right-hand side may be an int literal or a bounded product/sum of int
  literals, because `MAX_CAPTURE_BYTES = 10 * 1024 * 1024` is a real row and
  `ast.literal_eval` does not evaluate it. Anything else is `NO_CONSTANT` with
  the reason — never `eval`, which would also run whatever else is there.
- ``ts:<path>:<SYMBOL>`` — a `const SYMBOL = <number>` (a FUNCTION-LOCAL one
  included, resolved where it is rather than hoisted, because hoisting is a
  `client/**` edit) or a `--token: <number><unit>` custom property. The unit on
  a CSS token is READ, never guessed, and what happens to it depends on whether
  the row declares a conversion for the pair:

  * `(written, declared)` in `SOURCE_UNIT_CONVERSIONS` — converted by that
    factor, so `--t-fast: 0.12s` against a row declaring `ms` is 120. This is
    the row's declared unit doing the work, the same mechanism that matches
    `10 MB` against `10485760`; an undeclared pair converts nothing.
  * otherwise, an integer is taken as written and the unit suffix is stripped
    lexically, which is how `--fs-micro: 11px` is 11. That strip must stay
    separate from a conversion: a `px` stripper let loose on the `10 MB` row
    would make it match three different numbers.
  * otherwise (a fraction nobody declared a conversion for) `NO_CONSTANT`,
    naming both units, because the alternative is to read `0.12s` as 0.
- ``sh:<path>:<NAME>`` — both `${NAME:-N}` and `NAME=N`; both forms are in
  `.lefthook/scripts/`.
- ``toml:<path>:<dotted.key>`` — a value in a TOML document, reached by walking
  the tables the dotted key names rather than by matching its leaf: `timeout`
  appears in several tables of a real `pyproject.toml`, so a leaf search would
  resolve whichever one it met first and report RESOLVED on the wrong number.
  Parsed with `tomllib`, which is also what makes a commented-out old value free
  to ignore — a failure the textual limbs above each need their own guard for.
  The value must be a TOML integer: a string or a float is `NO_CONSTANT`,
  because coercing either would report a live value the row's drift check can no
  longer be trusted about, and a bool is not a threshold. There is no unit to
  strip and no magnitude to guess, so this kind registers no conversion pair
  (lg-carry-product-3289).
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
from decimal import Decimal, InvalidOperation
from pathlib import Path

import tomllib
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
    "hours": 1,
    "days": 1,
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

#: What one of the unit the CODE writes is worth in the unit a ROW declares,
#: for the pairs where the two genuinely differ. Declared as pairs on purpose:
#: a resolver free to convert any unit into any other would make a row match a
#: number it has no relationship to, and that is the opposite of a drift check.
#:
#: `client/src/index.css` writes every motion token in seconds (`--t-fast:
#: 0.12s`) and every document quotes them in milliseconds, which is the only
#: disagreement in the registry. `px` appears in no pair, so the font-scale
#: rows can only ever be read as written.
SOURCE_UNIT_CONVERSIONS: dict[tuple[str, str], int] = {
    ("s", "ms"): 1000,
    ("seconds", "ms"): 1000,
    ("minutes", "seconds"): 60,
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


def _resolve_python(root: Path, rel: str, symbol: str, declared_unit: str) -> Resolved:
    # A Python constant is written in its own unit and read as written; only
    # the CSS limb meets a unit the code spells differently from the row.
    del declared_unit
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


def _as_written(number: str) -> int | None:
    """``number`` as an integer, or None when it is written as a fraction."""
    try:
        decimal = Decimal(number)
    except InvalidOperation:
        return None
    return int(decimal) if decimal == decimal.to_integral_value() else None


def _css_number(rel: str, symbol: str, number: str, written: str, declared: str) -> Resolved:
    """A custom property's number, converted only through a DECLARED pair.

    See the module docstring: the written unit is read off the declaration,
    never guessed, and the only thing that may rescale the number is a pair the
    row's own unit puts in `SOURCE_UNIT_CONVERSIONS`.
    """
    pair = (written.strip().lower(), declared.strip().lower())
    factor = SOURCE_UNIT_CONVERSIONS.get(pair)
    if factor is not None:
        try:
            converted = Decimal(number) * factor
        except InvalidOperation:
            return _no_constant(f"{rel} declares {symbol} as {number!r}, which is not a number")
        if converted != converted.to_integral_value():
            return _no_constant(
                f"{rel} declares {symbol} as {number}{written}, which is not a whole "
                f"number of {pair[1]}"
            )
        value = int(converted)
        return Resolved(outcome=ResolutionOutcome.RESOLVED, value=value, value_in_unit=value)
    value = _as_written(number)
    if value is None:
        return _no_constant(
            f"{rel} declares {symbol} as {number}{written}, and no conversion from "
            f"{written!r} to the row's declared unit {declared!r} is registered in "
            "resolve.SOURCE_UNIT_CONVERSIONS"
        )
    return Resolved(outcome=ResolutionOutcome.RESOLVED, value=value, value_in_unit=value)


def _resolve_ts(root: Path, rel: str, symbol: str, declared_unit: str) -> Resolved:
    text, reason = _read(root / rel)
    if reason:
        return _no_constant(reason)
    stripped = _JS_LINE_COMMENT_RE.sub("", _BLOCK_COMMENT_RE.sub("", text))
    if symbol.startswith("--"):
        pattern = re.compile(
            rf"{re.escape(symbol)}(?![\w-])\s*:\s*(-?\d+(?:\.\d+)?)\s*([a-z%]*)\s*[;}}]"
        )
        matches = pattern.findall(stripped)
        if not matches:
            return _no_constant(f"{rel} declares no custom property {symbol}")
        number, written_unit = matches[-1]
        return _css_number(rel, symbol, number, written_unit, declared_unit)
    pattern = re.compile(
        rf"(?:const|let|var)\s+{re.escape(symbol)}(?![\w$])"
        r"(?:\s*:\s*[^=;]+)?\s*=\s*(-?\d+)\b"
    )
    matches = pattern.findall(stripped)
    if not matches:
        return _no_constant(f"{rel} declares no const {symbol}")
    value = int(matches[-1])
    return Resolved(outcome=ResolutionOutcome.RESOLVED, value=value, value_in_unit=value)


_SH_COMMENT_RE = re.compile(r"(?<!\$)#[^\n]*")


def _resolve_sh(root: Path, rel: str, symbol: str, declared_unit: str) -> Resolved:
    # As for Python: a shell default is read in the unit it is written in.
    del declared_unit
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


def _resolve_toml(root: Path, rel: str, key: str, declared_unit: str) -> Resolved:
    # `tomllib` hands back a typed int, so there is nothing to convert.
    del declared_unit
    text, reason = _read(root / rel)
    if reason:
        return _no_constant(reason)
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return _no_constant(f"{rel} does not parse as TOML: {exc}")
    found: object = document
    for segment in key.split("."):
        if not isinstance(found, dict):  # py-org: allow-isinstance - a parsed TOML value union
            return _no_constant(
                f"{rel} has no table at {segment!r} in {key}: it holds {found!r}, not a table"
            )
        if segment not in found:
            return _no_constant(f"{rel} declares no {segment!r} in {key}")
        found = found[segment]
    # A bool is an int in Python and a threshold is not a flag — the same trap
    # `_arithmetic` guards for the `python:` limb.
    if type(found) is not int:  # noqa: E721
        return _no_constant(
            f"{rel}:{key} is {found!r}, which is not a TOML integer: a threshold read "
            "through a coerced string or a truncated float is a number this row's drift "
            "check cannot be trusted about"
        )
    return Resolved(outcome=ResolutionOutcome.RESOLVED, value=found, value_in_unit=found)


_RESOLVERS = {
    "python": _resolve_python,
    "ts": _resolve_ts,
    "sh": _resolve_sh,
    "toml": _resolve_toml,
}


def resolve_locator(repo_root: Path, locator: str, declared_unit: str = "") -> Resolved:
    """What the code at ``repo_root`` says for ``locator``, or why it does not.

    ``declared_unit`` is the row's own unit, and the only thing it can do is
    select a registered conversion for a unit the code spells differently (see
    `SOURCE_UNIT_CONVERSIONS`). Called without it, every locator still reads
    the number as the code writes it.
    """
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
    return resolver(Path(repo_root), rel.strip(), symbol.strip(), declared_unit)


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
    resolved = resolve_locator(repo_root, spec.locator, spec.unit)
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
    "SOURCE_UNIT_CONVERSIONS",
    "UNIT_FACTORS",
    "quoted_number",
    "resolve_locator",
    "resolve_row",
    "value_in_declared_unit",
]
