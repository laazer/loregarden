"""The built-in command guards, asked about commands that already ran.

Each guard's answer depends on its own code and nothing about the run but the
command, so an answer can be kept beside `guard_version` and believed while the
version still matches.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import ModuleType
from urllib.parse import urlsplit

from loregarden.agents import (
    broad_kill_guard,
    control_plane_http_hook,
    hook_bypass_guard,
    shared_stash_guard,
    unleased_suite_guard,
)
from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.agents.mcp_context import resolve_api_base_url

_MODULES: dict[RuntimeGuard, ModuleType] = {
    RuntimeGuard.SHARED_STASH: shared_stash_guard,
    RuntimeGuard.UNLEASED_SUITE: unleased_suite_guard,
    RuntimeGuard.HOOK_BYPASS: hook_bypass_guard,
    RuntimeGuard.BROAD_KILL: broad_kill_guard,
    RuntimeGuard.CONTROL_PLANE_HTTP: control_plane_http_hook,
}
SHELL_GUARDS = tuple(_MODULES)


def _fingerprint(module: ModuleType) -> str:
    """Of a guard's code, the shell reader every guard shares, and this file."""
    digest = hashlib.sha256()
    for path in (module.__file__, shared_stash_guard.__file__, __file__):
        digest.update(Path(str(path)).read_bytes())
    return digest.hexdigest()[:16]


#: Taken at import, so it names the code this process is running.
_CODE = {guard: _fingerprint(module) for guard, module in _MODULES.items()}


def guard_version(guard: RuntimeGuard) -> str:
    """What a kept answer of ``guard`` must have been given by to still hold."""
    if guard is RuntimeGuard.CONTROL_PLANE_HTTP:
        return f"{_CODE[guard]} {resolve_api_base_url()}"
    return _CODE[guard]


def _might_bypass_hooks(command: str) -> bool:
    """True when a hook-bypass denial could fire; an ordinary git commit cannot."""
    lowered = command.lower()
    if "lefthook" in lowered or "hookspath" in lowered or "--no-veri" in lowered:
        return True
    if "git" not in lowered or "commit" not in lowered:
        return False
    return any(
        word.startswith("-") and not word.startswith("--") and word != "-" and "n" in word[1:]
        for word in command.split()
    )


def _names_control_plane(command: str, api_base: str) -> bool:
    host = urlsplit(api_base).hostname or ""
    return any(
        name in command for name in ("127.0.0.1", "localhost", "0.0.0.0", "::1", host) if name
    )


def guard_denial(guard: str, command: str) -> str:
    """Why ``guard`` would refuse ``command``, or ""."""
    if guard == RuntimeGuard.SHARED_STASH:
        return shared_stash_guard.denial(command, agent_run=True)
    if guard == RuntimeGuard.UNLEASED_SUITE:
        return unleased_suite_guard.denial(command)
    if guard == RuntimeGuard.HOOK_BYPASS:
        return hook_bypass_guard.denial(command) if _might_bypass_hooks(command) else ""
    if guard == RuntimeGuard.BROAD_KILL:
        return broad_kill_guard.denial(command)
    if guard == RuntimeGuard.CONTROL_PLANE_HTTP:
        api_base = resolve_api_base_url()
        if _names_control_plane(command, api_base):
            return control_plane_http_hook.denial(command, api_base)
    return ""
