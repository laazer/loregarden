"""Hand a launched instance an environment with the control plane's venv off.

The control plane is itself a Python process started from
``server/.venv``, and every child it spawns inherits that activation:
``VIRTUAL_ENV``, ``PYTHONHOME``, ``PYTHONPATH`` and a ``PATH`` whose first
entry is loregarden's own ``bin``. Poetry and uv both *honour* an already
activated ``VIRTUAL_ENV`` instead of resolving the project's own environment,
so ``poetry --directory server run python server/loremaker/manage.py
runserver`` ran loregarden's interpreter against loremaker's code and died on
``ModuleNotFoundError: lore_eden.capacity``. Every workspace whose template
shells a Python toolchain hits this, not only loremaker
(lg-carry-product-3529); the visible cost was two review lanes that could never
photograph a surface because the instance never booted.

``lore_eden``'s launcher merges ``spec.env`` over ``os.environ``, so a spec can
override a variable but never *remove* one, and blanking ``PYTHONPATH`` is not
the same as unsetting it (an empty entry means the current directory). The
removal is therefore expressed where it can be: as an ``/usr/bin/env -u …``
prefix on the command itself, which both launch paths carry through unchanged.

Scoped to foreign checkouts. loregarden's own templates run `uv run --project
server` inside this very checkout and *want* the activation they inherit, so a
command whose cwd is inside ``settings.repo_root`` is handed back untouched.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from lore_eden.instances import LaunchSpec
from loregarden.config import settings

#: Removed, not blanked: an empty `PYTHONPATH` puts the cwd on `sys.path`, and
#: an empty `VIRTUAL_ENV` is still a value poetry reports as an active env.
UNSET_FOR_FOREIGN_CHECKOUTS = ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")

#: `env` by absolute path: the prefix sets `PATH`, so resolving `env` through
#: the PATH it is about to replace would read the entry we are removing.
ENV_BINARY = "/usr/bin/env"


def own_checkout(cwd: Path) -> bool:
    """True when this command runs inside the control plane's own checkout."""
    return Path(cwd).resolve().is_relative_to(settings.repo_root.resolve())


def _venv_bin_dirs(environ: Mapping[str, str]) -> set[str]:
    """Every `bin` whose presence on PATH is this interpreter's activation.

    Three, because they are not always the same directory: the activated
    ``VIRTUAL_ENV`` (what `deactivate` itself takes off PATH), the configured
    checkout's venv, and the running interpreter's own prefix — the CLI points
    ``repo_root`` at the primary checkout while running a worktree's code.
    A *foreign* checkout's own venv is not in here and stays on PATH.
    """
    import sys

    dirs = {
        _normal(str(settings.repo_root / "server" / ".venv" / "bin")),
        _normal(str(Path(sys.prefix) / "bin")),
    }
    activated = environ.get("VIRTUAL_ENV")
    if activated:
        dirs.add(_normal(str(Path(activated) / "bin")))
    return dirs


def foreign_path(environ: Mapping[str, str]) -> str:
    """This environment's PATH with the control plane's venv `bin` entries out."""
    ours = _venv_bin_dirs(environ)
    inherited = environ.get("PATH", "")
    kept = [entry for entry in inherited.split(os.pathsep) if entry and _normal(entry) not in ours]
    return os.pathsep.join(kept)


def _normal(entry: str) -> str:
    try:
        return str(Path(entry).resolve())
    except OSError:
        return entry


def deactivating_prefix(environ: Mapping[str, str] | None = None) -> list[str]:
    """The ``env`` argv that un-activates this process's virtualenv."""
    source = os.environ if environ is None else environ
    prefix = [ENV_BINARY]
    for name in UNSET_FOR_FOREIGN_CHECKOUTS:
        prefix += ["-u", name]
    return [*prefix, f"PATH={foreign_path(source)}"]


def child_environment(cwd: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a child in ``cwd`` should get, explicitly rather than inherited.

    For loregarden's own checkout that is this process's environment verbatim.
    """
    source = dict(os.environ if environ is None else environ)
    if own_checkout(cwd):
        return source
    stripped = foreign_path(source)
    for name in UNSET_FOR_FOREIGN_CHECKOUTS:
        source.pop(name, None)
    source["PATH"] = stripped
    return source


def without_control_plane_venv(spec: LaunchSpec) -> LaunchSpec:
    """``spec`` with its command prefixed to drop this venv, for a foreign checkout.

    Idempotent, so a caller that wraps a spec twice does not stack prefixes.
    """
    if own_checkout(spec.cwd) or (spec.command and spec.command[0] == ENV_BINARY):
        return spec
    return replace(spec, command=[*deactivating_prefix(), *spec.command])
