"""The executable each CLI adapter spawns, and the env key that overrides its path.

A leaf module: model discovery needs the table, and `cli_settings` validates
runtime writes against discovery, so the table cannot live in `cli_settings`.
"""

from __future__ import annotations

# ``default``/``local``/``lmstudio`` spawn nothing local, so they are always
# available. Everything else is only selectable if the CLI is actually on PATH —
# picking one that is not turns every run into a raw ``FileNotFoundError``.
ADAPTER_BINARIES: dict[str, tuple[str, str]] = {
    "claude": ("claude", "LOREGARDEN_CLAUDE_BIN"),
    "cursor": ("cursor-agent", "LOREGARDEN_CURSOR_BIN"),
    "codex": ("codex", "LOREGARDEN_CODEX_BIN"),
    "opencode": ("opencode", "LOREGARDEN_OPENCODE_BIN"),
}
