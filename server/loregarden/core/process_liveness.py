"""Whether a pid is a live process on this host.

Kept free of server imports: the desktop launcher (`loregarden.__main__`) probes
its parent with it before the app is loaded.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

logger = logging.getLogger(__name__)

SendSignal = Callable[[int, int], None]


def pid_alive(pid: int, send_signal: SendSignal = os.kill) -> bool:
    """Whether `pid` is a live process on this host.

    Valid only because every run this control plane supervises — including a
    terminal handoff pasted into a shell — executes on the same machine as the
    control plane. There is no remote-execution path. `send_signal` is the seam
    for a caller that already injects its signal function (the orphan sweep).
    """
    try:
        send_signal(pid, 0)
    except ProcessLookupError:
        # silent-ok: "no such process" IS the answer, not a failure to get one
        return False
    except PermissionError:
        # silent-ok: EPERM proves the process exists; ownership is not our concern
        return True
    except OSError:
        logger.warning(
            "Could not probe pid %s for liveness; treating it as dead", pid, exc_info=True
        )
        return False
    return True
