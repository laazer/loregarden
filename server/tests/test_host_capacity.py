"""`services/capacity/host_capacity`: the host pool's ceiling, read without spawning a process.

The probe used to fork `sysctl -n hw.memsize` with a 5s timeout, and under memory
pressure the fork alone outran it — refusing host claims on a fresh pool at the
moment the machine was busiest. The properties:

- physical memory is read in-process, and agrees with `sysctl`;
- a read that fails says why, and never reports a size it did not read;
- a failed probe falls back to the last measured ceiling, or to unknown;
- memory in use is measured in-process, compressed memory included and swap
  beside it, and a part that cannot be read is None with a reason, never 0.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain.enums_capacity import DockerCeilingSource
from loregarden.services.capacity import host_capacity
from loregarden.services.capacity.docker_capacity import Ceiling


@pytest.fixture(name="probed")
def probed_fixture(monkeypatch) -> None:
    """Turn off conftest's config override, so the ceiling comes from the probe."""
    monkeypatch.setattr(settings, "host_capacity_cpus", 0.0)
    monkeypatch.setattr(settings, "host_capacity_memory_mb", 0)


def _fails() -> int:
    raise OSError(5, "sysctlbyname(hw.memsize) failed: Input/output error")


def test_physical_memory_is_read_without_spawning_a_process() -> None:
    with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("spawned")):
        probe = host_capacity.probe_host()

    assert probe.ok, probe.error
    assert probe.mem_total_bytes > 0


# Outside LOREGARDEN_EXPECT_OPTIONAL_TOOLS deliberately: this gates on a
# platform, not a tool, and a platform cannot be installed on a runner that
# does not have it.
@pytest.mark.skipif(sys.platform != "darwin", reason="hw.memsize is a macOS sysctl")
def test_the_in_process_read_agrees_with_sysctl() -> None:
    reported = subprocess.run(
        ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, check=True, timeout=60
    )

    assert host_capacity.probe_host().mem_total_bytes == int(reported.stdout)


@pytest.mark.parametrize(
    ("reader", "cause"),
    [(_fails, "Input/output error"), (lambda: 0, "read as 0 bytes")],
)
def test_a_failed_read_says_why_and_reports_no_size(reader, cause) -> None:
    probe = host_capacity.probe_host(read_memory=reader)

    assert not probe.ok
    assert cause in probe.error
    assert probe.mem_total_bytes == 0


def test_a_failed_probe_keeps_the_last_measured_ceiling(probed) -> None:
    measured = datetime(2026, 10, 3, tzinfo=timezone.utc)
    previous = Ceiling(
        cpus=7.0, memory_mb=48332, leases=6, source=DockerCeilingSource.PROBE, probed_at=measured
    )

    ceiling = host_capacity.resolve_host_ceiling(read_memory=_fails, previous=previous)

    assert ceiling.source is DockerCeilingSource.STALE_PROBE
    assert (ceiling.cpus, ceiling.memory_mb, ceiling.probed_at) == (7.0, 48332, measured)


def test_a_failed_first_probe_is_unknown_not_unlimited(probed) -> None:
    ceiling = host_capacity.resolve_host_ceiling(read_memory=_fails)

    assert ceiling.source is DockerCeilingSource.UNKNOWN
    assert not ceiling.known


# ---- memory in use ----------------------------------------------------------

_GB = 1 << 30


def test_memory_in_use_is_read_without_spawning_a_process() -> None:
    with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("spawned")):
        memory = host_capacity.read_host_memory()

    assert memory.error == ""
    assert 0 < memory.used < memory.total
    assert memory.swap_used >= 0


@pytest.mark.skipif(sys.platform != "darwin", reason="vm_stat is a macOS tool")
def test_the_in_process_read_agrees_with_vm_stat() -> None:
    """Catches a field misplaced in the struct, which would still be a plausible number."""
    out = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True, timeout=60).stdout
    pages = {
        name: int(rest.strip().rstrip("."))
        for name, _, rest in (line.partition(":") for line in out.splitlines()[1:])
    }
    expected = (
        pages["Anonymous pages"]
        - pages["Pages purgeable"]
        + pages["Pages wired down"]
        + pages["Pages occupied by compressor"]
    ) * os.sysconf("SC_PAGE_SIZE")

    memory = host_capacity.read_host_memory()

    # The machine moves between the two reads; a wrong field is off by far more.
    assert memory.used == pytest.approx(expected, abs=memory.total * 0.05)


def test_macos_counts_compressed_memory_as_used_and_file_cache_as_free() -> None:
    stats = host_capacity._VmStatistics64(
        internal_page_count=100,
        purgeable_count=10,
        wire_count=20,
        compressor_page_count=300,
        external_page_count=5000,
        free_count=7000,
    )

    assert host_capacity._darwin_used_bytes(stats, 16384) == (90 + 20 + 300) * 16384


def test_linux_reads_used_and_swap_from_meminfo(monkeypatch) -> None:
    monkeypatch.setattr(host_capacity, "_ON_DARWIN", False)
    monkeypatch.setattr(
        host_capacity,
        "_read_meminfo",
        lambda: (
            "MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: 400 kB\n"
            "SwapTotal: 500 kB\nSwapFree: 200 kB\n"
        ),
    )

    memory = host_capacity.read_host_memory(read_total=lambda: 1000 * 1024)

    assert (memory.used, memory.swap_used, memory.error) == (600 * 1024, 300 * 1024, "")


@pytest.mark.parametrize("text", ["MemTotal: 1000 kB\n", "MemTotal: x kB\n", "MemTotal:\n"])
def test_a_meminfo_it_cannot_parse_is_an_error(monkeypatch, text) -> None:
    monkeypatch.setattr(host_capacity, "_ON_DARWIN", False)
    monkeypatch.setattr(host_capacity, "_read_meminfo", lambda: text)

    memory = host_capacity.read_host_memory(read_total=lambda: 1000 * 1024)

    assert (memory.used, memory.swap_used) == (None, None)
    assert "memory in use" in memory.error and "swap in use" in memory.error


def test_a_part_that_cannot_be_read_is_none_and_the_rest_still_stands(caplog) -> None:
    memory = host_capacity.read_host_memory(
        read_total=lambda: 64 * _GB, read_used=_fails, read_swap=lambda: 0
    )

    assert (memory.total, memory.used, memory.swap_used) == (64 * _GB, None, 0)
    assert "could not read memory in use" in memory.error and "Input/output" in memory.error
    assert memory.as_dict()["used_mb"] is None
    assert "Host memory probe failed" in caplog.text


def test_zero_memory_in_use_is_a_failed_read_not_an_idle_machine() -> None:
    memory = host_capacity.read_host_memory(
        read_total=lambda: 64 * _GB, read_used=lambda: 0, read_swap=lambda: 0
    )

    assert memory.used is None
    assert "read as 0 bytes" in memory.error
