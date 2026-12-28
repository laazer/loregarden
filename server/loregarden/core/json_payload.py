"""Decoded JSON from outside (CLI streams, provider APIs, stored payloads), shape-checked once.

The control plane reads many payloads it does not own: a CLI's stream-json
line, a provider's usage body, a cache file a previous build wrote. Each one
used to be checked by hand, field by field, with `isinstance`. These adapters
are that check written once, through Pydantic, at the boundary where the
payload enters; past them a reader holds a `dict` or a `list`, not `object`.

Every function keeps the old hand-written answer exactly: a value of the wrong
shape reads as `None` (or is skipped from a list), never as an exception, since
a payload we do not own is allowed to change under us.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import StrictBool, StrictFloat, StrictInt, StrictStr, TypeAdapter, ValidationError

_OBJECT = TypeAdapter(dict[str, Any])
_LIST = TypeAdapter(list[Any])
_TEXT = TypeAdapter(StrictStr)
_INT = TypeAdapter(StrictInt)
_FLOAT = TypeAdapter(StrictFloat)
_BOOL = TypeAdapter(StrictBool)


def as_object(value: object) -> dict[str, Any] | None:
    """`value` when it is a JSON object, else None."""
    try:
        return _OBJECT.validate_python(value, strict=True)
    except ValidationError:  # silent-ok: "not an object" is this reader's answer; None says it
        return None


def as_list(value: object) -> list[Any] | None:
    """`value` when it is a JSON array, else None."""
    try:
        return _LIST.validate_python(value, strict=True)
    except ValidationError:  # silent-ok: "not an array" is this reader's answer; None says it
        return None


def as_text(value: object) -> str | None:
    """`value` when it is a JSON string, else None."""
    try:
        return _TEXT.validate_python(value)
    except ValidationError:  # silent-ok: "not a string" is this reader's answer; None says it
        return None


def as_int(value: object) -> int | None:
    """`value` when it is a JSON integer, else None; `true` and `3.0` are not integers."""
    try:
        return _INT.validate_python(value)
    except ValidationError:  # silent-ok: "not an integer" is this reader's answer; None says it
        return None


def as_float(value: object) -> float | None:
    """`value` when it is a JSON number (an integer included), else None; `true` is not one."""
    try:
        return _FLOAT.validate_python(value)
    except ValidationError:  # silent-ok: "not a number" is this reader's answer; None says it
        return None


def as_bool(value: object) -> bool | None:
    """`value` when it is a JSON boolean, else None; `1` and `"true"` are not booleans."""
    try:
        return _BOOL.validate_python(value)
    except ValidationError:  # silent-ok: "not a boolean" is this reader's answer; None says it
        return None


def objects_in(value: object) -> list[dict[str, Any]]:
    """The JSON objects in `value` when it is an array; other items, and a non-array, give none."""
    return [found for item in as_list(value) or [] if (found := as_object(item)) is not None]


def parse_object(text: str | bytes) -> dict[str, Any] | None:
    """The JSON object `text` holds, or None when it holds JSON that is not an object.

    Raises `json.JSONDecodeError` when `text` is not JSON at all, as `json.loads`
    does, so a caller that reports a corrupt line can still tell it apart from a
    line that is valid but not a message.
    """
    return as_object(json.loads(text))
