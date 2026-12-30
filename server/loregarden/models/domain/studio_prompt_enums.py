"""How a studio agent's live prompt stands against its file, and what a version changed."""

from __future__ import annotations

from enum import StrEnum


class RoleFileState(StrEnum):
    """An agent's live prompt against the file it came from."""

    MATCHES = "matches"
    #: Differs, and a person wrote the difference: file updates leave it alone.
    EDITED = "edited"
    #: Differs, and nobody wrote the difference: the file moved on.
    OUT_OF_DATE = "out_of_date"
    #: Made in Studio, so there is no file to match.
    NO_FILE = "no_file"
    #: It names a file that could not be read, so the two cannot be compared.
    UNREADABLE = "unreadable"


class VersionChange(StrEnum):
    """What one saved version changed, at its most consequential."""

    FIRST = "first"
    PROMPT = "prompt"
    SETTINGS = "settings"
    #: Startup or a migration offered the agent new MCP tools, and nothing else.
    TOOLS = "tools"
