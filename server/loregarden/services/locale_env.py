"""A locale for every process loregarden starts, whatever its own launcher gave it.

The server is often started with no ``LANG`` (by the desktop app, launchd or a
supervisor), while the shells agents and people run commands in set one from
the user's profile. Without a ``LANG``, a Python child coerces its own locale
(PEP 538) and adds ``LC_CTYPE`` to its environment; locale-sensitive code then
behaves one way under land verification and gates and another in every shell.
lmkr-execution-leaves-91 was refused landing for exactly that: loremaker's
`test_minimal_env_shape_is_unchanged_by_the_unconditional_scrub` failed with
the server's environment and passed in the repair agent's shell, at the same
commit, so no rerun could ever land it.

Set once at import (`config`), so every workspace's agents, gates, setup steps
and land verification inherit the same locale a shell would give them, and a
new workspace gets it without configuring anything.
"""

from __future__ import annotations

import logging
import os
from collections.abc import MutableMapping

logger = logging.getLogger(__name__)

#: What the operator's own shells use on this machine, and a locale every
#: macOS and Linux host this runs on provides.
DEFAULT_LOCALE = "C.UTF-8"


def prime_locale_env(environ: MutableMapping[str, str] = os.environ) -> bool:
    """Set ``LANG`` when neither ``LC_ALL`` nor ``LANG`` names a locale. True when it set one.

    A locale the launcher did choose is left alone, so an operator who runs the
    server under another locale keeps it.
    """
    if environ.get("LC_ALL", "").strip() or environ.get("LANG", "").strip():
        return False
    environ["LANG"] = DEFAULT_LOCALE
    logger.info(
        "No LANG or LC_ALL in this process's environment; set LANG=%s for every command it starts",
        DEFAULT_LOCALE,
    )
    return True
