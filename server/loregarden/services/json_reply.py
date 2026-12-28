"""Pull the JSON object out of a model's free-text reply."""

import re
from typing import Any

from pydantic import TypeAdapter, ValidationError

_OBJECT = TypeAdapter(dict[str, Any])


def extract_json_block(text: str) -> dict[str, Any] | None:
    """The first fenced ```json object in ``text``, else its outermost ``{...}``.

    ``None`` when the reply carries no JSON object at all, which every caller
    reads as "the model returned no payload" and reports as such.
    """
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    raw = fenced.group(1) if fenced else None
    if not raw:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            raw = text[start : end + 1]
    if not raw:
        return None
    try:
        return _OBJECT.validate_json(raw)
    except ValidationError:  # silent-ok: not a JSON object means "no payload"; callers report it
        return None
