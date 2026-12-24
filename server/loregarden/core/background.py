"""Start a piece of server work on its own thread, or inline when a test asks.

Every chat turn, agent run, orchestration and publish the API kicks off used to
carry its own copy of the same eight lines: read an environment switch, run the
work on the caller's thread if it is set, otherwise start a named daemon thread.
The rules those copies shared, kept here:

- **Off the request thread.** The work runs agents, git and network calls for
  minutes; an API handler that waited for it would hold the request open.
- **Daemon, and named.** A daemon thread never keeps a stopping process alive
  (drain decides what to wait for), and the name is how a thread dump or a
  stuck-run report says which turn or ticket a thread belongs to.
- **Inline under a switch.** The test suite sets both `InlineSwitch` variables
  so a scheduled turn has finished by the time the call returns, and a test can
  assert on its result without racing a thread.

What a caller adds around it stays with the caller: refusing while the process
drains, an in-flight guard against starting the same work twice, and releasing
that guard when ``Thread.start`` raises (it raises ``RuntimeError`` when the
process cannot start another thread; this function lets it propagate).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from enum import StrEnum


class InlineSwitch(StrEnum):
    """Environment variables that make background work run on the caller's thread."""

    #: Chat turns, agent runs, publishes, merge turns: everything but orchestration.
    RUNS = "LOREGARDEN_SYNC_RUNS"
    #: A ticket's whole pipeline, and resuming interrupted ones.
    ORCHESTRATION = "LOREGARDEN_SYNC_ORCHESTRATION"


def runs_inline(switch: InlineSwitch) -> bool:
    """Whether `switch` is on, so work it covers runs on the caller's thread."""
    return os.environ.get(switch) == "1"


def start_in_background(
    target: Callable[..., object],
    args: tuple[object, ...] = (),
    *,
    name: str,
    kwargs: Mapping[str, object] | None = None,
    inline_when: InlineSwitch = InlineSwitch.RUNS,
) -> None:
    """Run ``target(*args, **kwargs)`` on a named daemon thread, or now if `inline_when` is on."""
    call_kwargs = dict(kwargs or {})
    if runs_inline(inline_when):
        target(*args, **call_kwargs)
        return
    threading.Thread(target=target, args=args, kwargs=call_kwargs, name=name, daemon=True).start()
