"""The payload adapters that replaced hand-written `isinstance` shape checks.

Each one must give the answer the hand-written check gave: the value when it
has the shape, None (or nothing, for a list's items) when it does not.
"""

import json

import pytest
from loregarden.core.json_payload import as_list, as_object, as_text, objects_in, parse_object
from loregarden.dot_line import SYS, Dot, LogLine
from loregarden.services.worktree_premises import KeepReason
from loregarden.services.worktree_receipt import Receipt, Unresolved

SHAPES = [{"a": 1}, {}, [1, "x"], [], "text", "", 3, 2.5, True, None]


@pytest.mark.parametrize("value", SHAPES)
def test_each_adapter_agrees_with_the_check_it_replaced(value: object) -> None:
    assert as_object(value) == (value if type(value) is dict else None)
    assert as_list(value) == (value if type(value) is list else None)
    assert as_text(value) == (value if type(value) is str else None)


def test_objects_in_keeps_only_the_objects_of_an_array() -> None:
    assert objects_in([{"a": 1}, "x", 3, None, {"b": 2}, []]) == [{"a": 1}, {"b": 2}]
    assert objects_in({"a": 1}) == []
    assert objects_in(None) == []


def test_parse_object_tells_not_json_from_not_an_object() -> None:
    assert parse_object('{"type": "result"}') == {"type": "result"}
    assert parse_object("[1, 2]") is None
    assert parse_object('"text"') is None
    with pytest.raises(json.JSONDecodeError):
        parse_object("{not json")


def test_a_receipt_keeps_nothing_and_an_unresolved_keeps_its_reason() -> None:
    assert Receipt(sha="abc", branch="b").keep_reason is None
    reason = next(iter(KeepReason))
    assert Unresolved(reason=reason, detail="d").keep_reason is reason


def test_a_log_segment_keeps_its_parts_through_dispatch() -> None:
    assert (SYS / Dot("p", "q")).text == "p · q"
    assert (SYS / LogLine("OUT", "a", "b")).text == "a · b"
    assert (SYS / None).text == ""
    assert (SYS / 7).text == "7"
