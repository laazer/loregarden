"""The liveness signal for work that runs INSIDE the serving process.

Every other capacity lease names a holder whose death settles the question:
`capacity run`'s python, an agent's CLI subprocess, a shell. The reaper's
cheapest rule — `reclaim_dead_holders` — reads that pid and frees the grant the
moment it is gone.

A gate run and a land verification driven over MCP have no such pid. They run in
a uvicorn worker thread and stamp `holder_pid` with `os.getpid()`, so
`pid_alive(holder_pid)` is true for as long as loregarden is up. Observed
2026-12-14 23:50Z: lease `1d878a0a`, `gates land-verify bbde8889017f ·
loregarden · lg-carry-product-817`, `held`, 3 cpus / 8192 MB, holder_pid 9578 =
`uvicorn loregarden.main:app`. No pytest anywhere on the host and no land-verify
worktree — the work was gone — and the next cut of the same publish sat queued
at place 2 behind a lease nothing would release. Only the TTL would have freed
it, 30 minutes later (lg-carry-product-3343).

Such a lease therefore carries a signal the reaper CAN falsify: a renew
performed while the work runs, with a bound well under the TTL
(`docker_ledger.heartbeat_stale` reads it back). The renew is performed by a
daemon thread that watches **the thread doing the work** and stops the moment
that thread is gone. That watch is what makes it a liveness signal rather than a
keepalive: a worker killed, or one that returned without reaching its release,
stops being renewed within the bound and the reaper frees the grant on the next
poll — no process to inspect, nothing for an operator to force-release.

What it deliberately does not do is judge a lease that promised no heartbeat. A
null bound means "not judged by the renew", never "stale"; such a lease is
*reported* by `services/in_server_lease_invariant.py` instead, because an
in-server hold no rule can free is the state this module was written for.
"""

from __future__ import annotations

import logging
import threading

from loregarden.models.domain import DockerLease
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity.capacity_progress import SessionFactory
from loregarden.services.capacity.docker_leases import renew_lease
from loregarden.services.capacity.docker_ledger import HEARTBEAT_BOUND_SECONDS
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)

#: How often the work's thread is confirmed and the lease renewed. A quarter of
#: `HEARTBEAT_BOUND_SECONDS`, so three consecutive failed writes are needed
#: before a live hold could be judged stale.
HEARTBEAT_INTERVAL_SECONDS = 30.0


class InServerHeartbeat:
    """Renews one in-server lease while the thread doing its work is alive.

    Started by whoever takes the lease and stopped by whoever releases it. The
    stop is not what makes it honest — the watched thread is: a holder that dies
    or returns without releasing stops the renew by itself.
    """

    def __init__(
        self,
        session_factory: SessionFactory,
        lease_id: str,
        *,
        bound_seconds: int = HEARTBEAT_BOUND_SECONDS,
        interval: float = HEARTBEAT_INTERVAL_SECONDS,
        watch: threading.Thread | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._lease_id = lease_id
        self._bound_seconds = bound_seconds
        self._interval = interval
        self._watch = watch or threading.current_thread()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"capacity-in-server-{lease_id[:8]}", daemon=True
        )

    def start(self) -> InServerHeartbeat:
        """Promise the renew on the lease, then begin performing it.

        The promise is written first, and the thread is only started once it
        succeeded: a lease judged by a renew nothing performs would be reclaimed
        under live work.
        """
        if not self._promise():
            return self
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def __enter__(self) -> InServerHeartbeat:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def _promise(self) -> bool:
        """Stamp the bound and a first renew. False when nothing was promised."""
        try:
            with self._session_factory() as session:
                lease = session.get(DockerLease, self._lease_id)
                if lease is None:
                    logger.warning(
                        "capacity: no lease %s to promise a heartbeat on", self._lease_id
                    )
                    return False
                lease.heartbeat_bound_seconds = self._bound_seconds
                lease.last_renewed_at = utcnow()
                session.add(lease)
                session.commit()
                return True
        except SQLAlchemyError as exc:
            # Nothing was promised, so nothing judges this lease by a renew: it
            # keeps the behaviour it had before, which is the TTL.
            logger.warning(
                "capacity: could not promise a heartbeat on %s, so it is judged by its TTL "
                "alone: %s",
                self._lease_id,
                exc,
            )
            return False

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            if not self._watch.is_alive():
                # The work's thread is gone and did not release. Stop renewing
                # and say so: the reaper frees the grant within the bound.
                logger.warning(
                    "capacity: the thread holding lease %s is gone without releasing it; its "
                    "heartbeat stops and the reaper reclaims the grant within %ss",
                    self._lease_id,
                    self._bound_seconds,
                )
                return
            if not self.renew():
                return

    def renew(self) -> bool:
        """One renew. False when the lease is no longer occupying capacity."""
        try:
            with self._session_factory() as session:
                if renew_lease(session, self._lease_id) is None:
                    logger.warning(
                        "capacity: lease %s was reclaimed while the work it covers still runs",
                        self._lease_id,
                    )
                    return False
        except SQLAlchemyError as exc:
            # A locked database. One miss costs nothing at a quarter of the
            # bound, so keep going rather than abandoning the renew.
            logger.warning("capacity: could not renew lease %s: %s", self._lease_id, exc)
        return True
