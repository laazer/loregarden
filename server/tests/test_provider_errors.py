"""Which failures read as the provider's API or CLI broken: shapes from real failed runs."""

from __future__ import annotations

import pytest
from loregarden.services.provider_errors import provider_error

_CLAUDE_RESULT = (
    '{"is_error":true,"num_turns":1,"terminal_reason":"api_error","subtype":"success",'
    '"result":"API Error: %s","type":"result"}'
)


@pytest.mark.parametrize(
    ("stdout", "stderr", "what"),
    [
        (
            "",
            "ENOENT: Bun could not find a file, and the code that produces this error is "
            "missing a better error.",
            "its CLI crashed",
        ),
        (
            "",
            " ⚠ Workspace Trust Required    Cursor Agent can execute code and access files "
            "in this directory.   Do you trust the contents of this directory?",
            "its CLI refused to start in this checkout",
        ),
        ("", "RetriableError: [unavailable] Error", "its API was unavailable"),
        (
            "{}\n" + _CLAUDE_RESULT % "529 Overloaded. This is a server-side issue",
            "",
            "its API returned a server error",
        ),
    ],
)
def test_a_broken_api_or_cli_is_named(stdout: str, stderr: str, what: str):
    assert provider_error(stdout, stderr) == what


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [
        # The machine, not the provider: every provider would meet the same.
        (
            _CLAUDE_RESULT % "Can't reach the API server — check your internet or DNS (ENOTFOUND)",
            "",
        ),
        (
            _CLAUDE_RESULT % "Connection lost mid-response. The response above may be incomplete.",
            "",
        ),
        # Out of tokens is its own reason.
        ("", "ActionRequiredError: You've hit your usage limit"),
        # An agent writing about the signatures, in a run that failed for its own work.
        (
            "Matched ' ⚠ Workspace Trust Required' and 'API Error: 529' in the fixture.\n"
            '{"type":"result","is_error":true,"result":"3 tests failed"}',
            "",
        ),
        ("", "3 tests failed in test_runs.py"),
        ("", ""),
    ],
)
def test_anything_else_is_not_the_provider_broken(stdout: str, stderr: str):
    assert provider_error(stdout, stderr) == ""
