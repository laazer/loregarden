"""The helpers that were copied module by module, each now with one home.

Every former copy resolves to the same object, so a fix to one is a fix to all,
and the shared behavior is pinned here once.
"""

import errno
import signal
from unittest import mock

import pytest
from loregarden import __main__ as launcher
from loregarden.core import percentile, process_liveness, timestamps
from loregarden.services import (
    codex_provider_usage,
    doctor_dev_server,
    exit_action_ledger,
    orphaned_temp_processes,
    usage_service,
)
from loregarden.services.capacity import docker_leases
from loregarden.services.orphaned_temp_processes import OrphanSweep, ProcessRow
from loregarden.services.runs import (
    run_duration_stats,
    run_lease,
    run_resupervise,
    run_service,
    run_steering,
)
from loregarden.services.stages import stage_attempt_stats


def test_every_former_copy_resolves_to_its_one_home() -> None:
    assert run_duration_stats.nearest_rank_percentile is percentile.nearest_rank_percentile
    assert stage_attempt_stats.nearest_rank_percentile is percentile.nearest_rank_percentile
    for module in (
        launcher,
        run_lease,
        run_service,
        docker_leases,
        doctor_dev_server,
        orphaned_temp_processes,
    ):
        assert module.pid_alive is process_liveness.pid_alive, module.__name__
    assert run_steering.selected_run_adapter is exit_action_ledger.selected_run_adapter
    assert run_resupervise.selected_run_adapter is exit_action_ledger.selected_run_adapter
    assert usage_service.iso_from_text is timestamps.iso_from_text
    assert codex_provider_usage.iso_from_text is timestamps.iso_from_text
    for module, name in (
        (run_duration_stats, "_percentile"),
        (stage_attempt_stats, "_percentile"),
        (orphaned_temp_processes, "_alive"),
        (doctor_dev_server, "_alive"),
        (launcher, "_process_alive"),
        (run_steering, "_selected_adapter"),
        (run_resupervise, "_selected_adapter"),
        (usage_service, "_iso_from_text"),
        (codex_provider_usage, "_iso_from_text"),
        (usage_service, "_cursor_state_db"),
    ):
        assert not hasattr(module, name), f"{module.__name__}.{name} is a copy again"


@pytest.mark.parametrize(
    ("values", "fraction", "expected"),
    [
        ([], 0.95, None),
        ([7], 0.95, 7),
        ([3, 1, 2], 0.5, 2),
        (list(range(1, 21)), 0.95, 20),
        ([1.5, 0.5, 2.5, 3.5], 0.95, 3.5),
        ([10, 20, 30, 40], 0.0, 10),
    ],
)
def test_nearest_rank_percentile(values: list[float], fraction: float, expected: float) -> None:
    assert percentile.nearest_rank_percentile(values, fraction) == expected


def _raising(exc: BaseException):
    def send(_pid: int, _sig: int) -> None:
        raise exc

    return send


def test_pid_alive_reads_each_probe_answer() -> None:
    assert process_liveness.pid_alive(1, lambda _p, _s: None) is True
    assert process_liveness.pid_alive(1, _raising(ProcessLookupError())) is False
    assert process_liveness.pid_alive(1, _raising(PermissionError())) is True


def test_pid_alive_reports_an_unexpected_probe_failure() -> None:
    with mock.patch.object(process_liveness.logger, "warning") as warn:
        assert process_liveness.pid_alive(1, _raising(OSError(errno.EIO, "io"))) is False
    warn.assert_called_once()


def test_orphan_sweep_records_a_foreign_owned_pid_instead_of_crashing() -> None:
    """The orphan sweep's own copy let EPERM escape the liveness probe and abort
    the whole pass. With the shared probe, EPERM reads as alive, the SIGKILL is
    refused, and the pid lands in `failed` where the sweep reports it."""
    calls: list[int] = []

    def send(_pid: int, sig: int) -> None:
        calls.append(sig)
        if sig != signal.SIGTERM:
            raise PermissionError(errno.EPERM, "not ours")

    sweep = OrphanSweep()
    orphaned_temp_processes._stop(  # noqa: SLF001 - the sweep's own stop step
        [(ProcessRow(pid=4242, uid=0, command="x"), "/tmp/gone")],
        send_signal=send,
        grace_seconds=0.0,
        sweep=sweep,
    )
    assert [f.pid for f in sweep.failed] == [4242]
    assert sweep.stopped == []
    assert signal.SIGKILL in calls


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-10T01:02:03Z", "2026-12-10T01:02:03+00:00"),
        ("2026-12-10T01:02:03+02:00", "2026-12-10T01:02:03+02:00"),
        ("", None),
        ("   ", None),
        ("not a date", None),
        (None, None),
        (1765328523, None),
    ],
)
def test_iso_from_text(value: object, expected: str | None) -> None:
    assert timestamps.iso_from_text(value) == expected
