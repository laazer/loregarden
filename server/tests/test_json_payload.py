"""The payload adapters that replaced hand-written `isinstance` shape checks.

Each one must give the answer the hand-written check gave: the value when it
has the shape, None (or nothing, for a list's items) when it does not.
"""

import json

import pytest
from loregarden.core.json_payload import (
    as_bool,
    as_float,
    as_int,
    as_list,
    as_object,
    as_text,
    objects_in,
    parse_object,
)
from loregarden.dot_line import SYS, Dot, LogLine
from loregarden.mcp.tool_args import (
    coerce_mapping,
    coerce_optional_bool,
    coerce_optional_int,
    coerce_string,
    coerce_string_list,
)
from loregarden.services.worktree_premises import KeepReason
from loregarden.services.worktree_receipt import Receipt, Unresolved

SHAPES = [{"a": 1}, {}, [1, "x"], [], "text", "", 3, 2.5, True, None]


@pytest.mark.parametrize("value", SHAPES)
def test_each_adapter_agrees_with_the_check_it_replaced(value: object) -> None:
    assert as_object(value) == (value if type(value) is dict else None)
    assert as_list(value) == (value if type(value) is list else None)
    assert as_text(value) == (value if type(value) is str else None)
    # bool is an int subclass; the old checks ruled it out by hand, so must these.
    assert as_int(value) == (value if type(value) is int else None)
    assert as_bool(value) == (value if type(value) is bool else None)
    assert as_float(value) == (value if type(value) in (int, float) else None)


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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [({"a": 1}, {"a": 1}), ('{"a": 1}', {"a": 1}), ("  ", {}), ("[1]", {}), ("{bad", {}), (7, {})],
)
def test_tool_arguments_read_as_a_mapping_as_before(raw: object, expected: dict) -> None:
    assert coerce_mapping(raw) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("", None), (4, 4), (4.0, 4), (" 5 ", 5), ("  ", None)],
)
def test_an_optional_int_reads_as_before(value: object, expected: int | None) -> None:
    assert coerce_optional_int(value, field="n") == expected


@pytest.mark.parametrize("value", [True, 4.5, "five", [1]])
def test_an_optional_int_refuses_what_it_refused(value: object) -> None:
    with pytest.raises(ValueError, match="n must be an integer"):
        coerce_optional_int(value, field="n")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        ("yes", True),
        ("off", False),
        (1, True),
        (0, False),
        (None, False),
    ],
)
def test_an_optional_bool_reads_as_before(value: object, expected: bool) -> None:
    assert coerce_optional_bool(value) is expected


def test_a_required_string_refuses_blank_text_and_stringifies_the_rest() -> None:
    assert coerce_string("  a ", field="f") == "a"
    assert coerce_string(12, field="f") == "12"
    for blank in (None, "   "):
        with pytest.raises(ValueError, match="f is required"):
            coerce_string(blank, field="f")


def test_a_string_list_reads_text_json_and_lists_as_before() -> None:
    assert coerce_string_list("- a\n* b\n", field="f") == ["a", "b"]
    assert coerce_string_list('["a", " b "]', field="f") == ["a", "b"]
    assert coerce_string_list(["a", "", 3], field="f") == ["a", "3"]
    assert coerce_string_list("", field="f") == []
    with pytest.raises(ValueError, match="must be a list of strings"):
        coerce_string_list(5, field="f")
