"""`extract_json_block`: the JSON object in a model's reply, or None when there is none."""

import pytest
from loregarden.services.json_reply import extract_json_block


def test_a_fenced_object_wins_over_braces_elsewhere_in_the_reply():
    reply = 'Note {not json}.\n```json\n{"summary": "ok", "n": 2}\n```\nDone.'

    assert extract_json_block(reply) == {"summary": "ok", "n": 2}


def test_an_unfenced_reply_is_read_from_its_outermost_braces():
    assert extract_json_block('Here: {"a": {"b": 1}} — that is all') == {"a": {"b": 1}}


@pytest.mark.parametrize(
    "reply",
    [
        "no json here",
        "```json\n[1, 2]\n```",  # an array is not the object every caller reads
        "{ broken: json }",
        "",
    ],
)
def test_a_reply_with_no_json_object_is_none(reply: str):
    assert extract_json_block(reply) is None
