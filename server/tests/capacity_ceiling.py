"""An 8-cpu docker pool, pinned so capacity tests do not read this machine.

The ceiling is measured from the real daemon at startup, so a test that asserts
on admission, on the line, or on the reaper would otherwise pass or fail on
whatever the host happens to be — 8 cpus here, 2 on a CI runner. Every suite
that exercises those paths pins the same ceiling, so it lives here rather than
being copied into each one (lg-carry-product-3338 added the sixth copy, and the
organization gate refused it, correctly).

`CONFIG_OVERRIDE` is the source that stops the startup sweep re-measuring it.
"""

from __future__ import annotations

from loregarden.models.domain import DockerCapacityPool, DockerCeilingSource
from loregarden.services.capacity import docker_leases
from sqlmodel import Session

CEILING_CPUS = 8.0
CEILING_MEMORY_MB = 8192
CEILING_LEASES = 8


def pin_docker_ceiling(session: Session) -> DockerCapacityPool:
    """Set the docker pool to the shared test ceiling and return it."""
    pool = docker_leases.load_pool(session)
    pool.ceiling_cpus = CEILING_CPUS
    pool.ceiling_memory_mb = CEILING_MEMORY_MB
    pool.ceiling_leases = CEILING_LEASES
    pool.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
    session.add(pool)
    session.commit()
    return pool
