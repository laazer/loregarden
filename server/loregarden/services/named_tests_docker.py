"""A named test that could not reach Docker is rerun where Docker is, or not judged.

The docker CLI finds its daemon through its context. A library given
`DOCKER_HOST`, or the default `/var/run/docker.sock`, does not look there, and
Docker Desktop keeps its socket under the home directory. So on this machine an
agent proved lmkr-deploy-product-36's container tests with `DOCKER_HOST`
exported in its own shell, the rerun before the gate had no such variable, and
three rounds sent the ticket back to verify over code that was right.

The address is given only to a run that failed for want of it. Exporting it to
every rerun would change what a test of the default address sees.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from collections.abc import Callable

from loregarden.models.domain import GateOutcome
from loregarden.services.capacity.docker_subprocess import run_docker, run_docker_active_endpoint
from loregarden.services.land_verification import VerifyOutcome

logger = logging.getLogger(__name__)

DOCKER_HOST_ENV = "DOCKER_HOST"

#: What docker-py, the docker CLI and dockerode print when no daemon answers.
_UNREACHABLE = re.compile(
    r"Error while fetching server API version"
    r"|Cannot connect to the Docker daemon"
    r"|failed to connect to the docker API"
    r"|connect (?:ENOENT|ECONNREFUSED) \S*docker\S*\.sock",
    re.IGNORECASE,
)


def _asked(ask: Callable[[], subprocess.CompletedProcess]) -> str:
    """What docker printed, or "" when it could not be asked or refused."""
    try:
        answer = ask()
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("docker could not be asked about its daemon", exc_info=True)
        return ""
    if answer.returncode != 0:
        logger.warning("docker refused a question about its daemon: %s", answer.stderr.strip())
        return ""
    return answer.stdout.strip()


def _address_to_give() -> str:
    """The local daemon's address, when the environment does not already name one.

    A remote context (ssh, tcp) is not offered: a test written against a local
    daemon would start containers on somebody else's machine.
    """
    if os.environ.get(DOCKER_HOST_ENV):
        return ""
    endpoint = _asked(run_docker_active_endpoint)
    return endpoint if endpoint.startswith("unix://") else ""


def _daemon_answers() -> bool:
    return bool(_asked(lambda: run_docker(["version", "--format", "{{.Server.Version}}"])))


def rerun_where_docker_is(
    outcome: VerifyOutcome, run: Callable[[dict[str, str]], VerifyOutcome]
) -> VerifyOutcome:
    """``outcome``, unless it failed for want of Docker: then the run that had its address.

    UNAVAILABLE when no daemon answers at all: that is a fact about the machine,
    and another agent turn on the ticket cannot change it.
    """
    if outcome.outcome is not GateOutcome.FAILED or not _UNREACHABLE.search(outcome.output):
        return outcome
    address = _address_to_give()
    if address:
        logger.warning("named tests could not reach Docker; rerunning at %s", address)
        outcome = run({DOCKER_HOST_ENV: address})
        if outcome.outcome is not GateOutcome.FAILED or not _UNREACHABLE.search(outcome.output):
            return outcome
    if _daemon_answers():
        return outcome
    return VerifyOutcome(
        ok=False,
        outcome=GateOutcome.UNAVAILABLE,
        command=outcome.command,
        exit_code=outcome.exit_code,
        output=outcome.output,
        detail="the tests need Docker and no Docker daemon answered; start Docker, then resume",
    )
