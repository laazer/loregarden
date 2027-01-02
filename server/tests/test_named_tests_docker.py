"""A rerun that could not reach Docker is run where Docker is, or blamed on the machine.

lmkr-deploy-product-36 was sent back to verify three times over container tests
that passed for the agent, which had exported `DOCKER_HOST` in its own shell,
and failed in the rerun before the gate, which had no such variable.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import GateOutcome
from loregarden.services import named_tests, named_tests_docker
from loregarden.services.capacity import docker_subprocess
from loregarden.services.land_verification import VerifyOutcome
from loregarden.services.named_tests import NamedTestRun, _run_batches
from loregarden.services.orchestration_profile import CriterionTestCommand

SOCKET = "unix:///home/someone/.docker/run/docker.sock"
UNREACHABLE = (
    "E docker.errors.DockerException: Error while fetching server API version: "
    "('Connection aborted.', FileNotFoundError(2, 'No such file or directory'))"
)
COMMAND = CriterionTestCommand(prefix="", command="pytest {tests}", strip_prefix=False)


def _failed(output: str) -> VerifyOutcome:
    return VerifyOutcome(ok=False, outcome=GateOutcome.FAILED, exit_code=1, output=output)


PASSED = VerifyOutcome(ok=True, outcome=GateOutcome.PASSED, exit_code=0)


@pytest.fixture(name="machine")
def machine_fixture(monkeypatch):
    """Docker's answers, and the env each rerun was given."""
    state = {"endpoint": SOCKET, "answers": True, "outcomes": [], "envs": []}
    monkeypatch.delenv("DOCKER_HOST", raising=False)

    def said(text: str) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess([], 0 if text else 1, stdout=text, stderr="")

    def verify(command, cwd, *, footprint, extra_env):
        state["envs"].append(extra_env)
        return state["outcomes"].pop(0)

    monkeypatch.setattr(
        named_tests_docker, "run_docker_active_endpoint", lambda: said(state["endpoint"])
    )
    monkeypatch.setattr(
        named_tests_docker, "run_docker", lambda args: said("29.0" if state["answers"] else "")
    )
    monkeypatch.setattr(named_tests, "run_verify_command", verify)
    return state


def _run(root: Path) -> NamedTestRun:
    result = NamedTestRun()
    _run_batches([("crit", COMMAND, ["tests/test_box.py::test_starts"])], root, result)
    return result


def test_a_run_that_missed_docker_is_rerun_at_its_address(machine, tmp_path):
    machine["outcomes"] = [_failed(UNREACHABLE), PASSED]

    result = _run(tmp_path)

    assert [run.outcome for run in result.runs] == [GateOutcome.PASSED] and not result.unavailable
    assert ["DOCKER_HOST" in env for env in machine["envs"]] == [False, True]
    assert machine["envs"][1]["DOCKER_HOST"] == SOCKET


def test_tests_that_fail_with_docker_in_reach_stay_failed(machine, tmp_path):
    machine["outcomes"] = [_failed(UNREACHABLE), _failed("assert 1 == 2")]

    result = _run(tmp_path)

    assert [run.outcome for run in result.runs] == [GateOutcome.FAILED] and not result.unavailable


def test_no_docker_at_all_is_the_machines_problem(machine, tmp_path):
    machine.update(endpoint="", answers=False, outcomes=[_failed(UNREACHABLE)])

    result = _run(tmp_path)

    assert "start Docker" in result.unavailable


def test_an_unreachable_error_while_docker_answers_is_a_real_failure(machine, tmp_path):
    """Code that builds its own wrong address fails however the run is started."""
    machine["outcomes"] = [_failed(UNREACHABLE), _failed(UNREACHABLE)]

    result = _run(tmp_path)

    assert [run.outcome for run in result.runs] == [GateOutcome.FAILED] and not result.unavailable


@pytest.mark.parametrize(
    ("endpoint", "ambient"),
    [("ssh://build@elsewhere", ""), (SOCKET, "unix:///already/chosen.sock")],
    ids=["a-remote-daemon", "an-address-already-set"],
)
def test_no_address_is_given_that_would_move_the_tests(
    machine, tmp_path, monkeypatch, endpoint, ambient
):
    machine.update(endpoint=endpoint, outcomes=[_failed(UNREACHABLE)])
    if ambient:
        monkeypatch.setenv("DOCKER_HOST", ambient)

    _run(tmp_path)

    assert len(machine["envs"]) == 1


def test_an_ordinary_failure_never_asks_docker(machine, tmp_path, monkeypatch):
    monkeypatch.setattr(named_tests_docker, "_asked", lambda ask: pytest.fail("asked docker"))
    machine["outcomes"] = [_failed("assert 1 == 2")]

    assert [run.outcome for run in _run(tmp_path).runs] == [GateOutcome.FAILED]


def test_the_endpoint_question_is_one_fixed_read(monkeypatch):
    asked = []

    def spawn(argv, **kwargs):
        asked.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, stdout=SOCKET, stderr="")

    monkeypatch.setattr(docker_subprocess.subprocess, "run", spawn)
    docker_subprocess.run_docker_active_endpoint()

    assert asked == [["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]]
