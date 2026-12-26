"""What could not run this session: recorded always, escalated only when demanded.

`toolchain.need_optional_commands` skips a site whose optional host tool
(tmux, bash, ssh-keygen) is absent and records it. This reports that register
when the session finishes: a sidecar file beside lore-eden's profile, which
`.github/scripts/suite_timing.py skips` counts, and — under
`LOREGARDEN_EXPECT_OPTIONAL_TOOLS=1` — an exit of 69.

Two rules are the design rather than detail.

* **The escalation applies to the recorded value, never instead of it.** The
  sidecar is byte-identical with the variable set and unset; only the exit
  status and the summary differ. A `pytest.fail` at the call site would write
  ``outcome="failed"`` into the profile row the report counts.
* **69, not 1.** `gate_enums.py:35-41` records what exit 1 costs here: it
  routes the block to the stage's own agent, and no agent can install a
  toolchain it cannot see. The code is `check_outcome.EX_UNAVAILABLE`, the one
  `.lefthook/scripts/workspace-gates.sh` already routes to a person.

Under pytest-xdist every worker is its own process with its own register, so
each writes its own sidecar (suffixed with the worker id) and the controller
reports the union. Only the controller prints and escalates: a worker's exit
status is not the run's.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import pytest
from tests import toolchain
from tests.repo_paths import OWN_CHECKOUT_ROOT


def _check_outcome() -> Any:
    """The shared outcome vocabulary, loaded by path: a hook is not importable.

    Read from the checkout these tests live in rather than through
    `LOREGARDEN_REPO_ROOT`, because the file belongs to this branch.
    """
    source = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "check_outcome.py"
    spec = importlib.util.spec_from_file_location("check_outcome", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK_OUTCOME = _check_outcome()
EX_UNAVAILABLE = CHECK_OUTCOME.EX_UNAVAILABLE
COULD_NOT_RUN = CHECK_OUTCOME.CheckOutcome.COULD_NOT_RUN.value

#: Where this run writes what could not run. CI points it beside the shard's
#: lore-eden profile and uploads both; a developer's `pytest` sets nothing and
#: the hook stays harmless.
SIDECAR_ENV = "LOREGARDEN_COULD_NOT_RUN"
#: xdist marks a worker process with this, carrying the worker's id.
WORKER_ENV = "PYTEST_XDIST_WORKER"
#: Which shard of how many this process is, from CI's matrix. The reader
#: learns the run's shard count from the run rather than from a constant that
#: drifts when the matrix changes, and a partition read in part is an error.
SHARD_ENV = "LOREGARDEN_TEST_SHARD"
SHARDS_ENV = "LOREGARDEN_TEST_SHARDS"
#: The sidecar's schema, so a reader can tell a new shape from a short count.
SCHEMA_VERSION = 1

#: The default: the skip stands, and the run says so as information.
COULD_NOT_RUN_SUMMARY = (
    "[loregarden tests] {n} test(s) - could not run (a host tool is missing; "
    "install it or demand it with {var}=1)."
)
#: Expect mode, with nothing else wrong: the run itself is the could-not-run.
EXPECTED_SUMMARY = (
    "[loregarden tests] {n} test(s) - could not run ({var}=1 demands tools this "
    "host lacks; install or unset it)."
)
#: A real failure outranks an unavailable run — workspace-gates.sh:40-41's rule,
#: reused for its stated reason: the failure is the thing that can be fixed.
OUTRANKED_SUMMARY = (
    "[loregarden tests] a real failure outranks {n} could-not-run test(s); read "
    "the failure first, then install the tools."
)
#: A record nobody kept is the defect this ticket is about, one layer down.
SIDECAR_WARNING = (
    "[loregarden tests] the could-not-run record was not written; re-run with a "
    "writable {var}, or unset it."
)
#: One group of sites that lost the same tool. The escalation line's shape
#: (`workspace-gates.sh:137`) with a COUNT as its subject, not a node id: a node
#: id is about 90 characters on its own, so a per-record line in this shape
#: cannot open within the row. Every node id is still named, one per
#: continuation line after the opening sentence.
SITE_MESSAGE = (
    "[loregarden tests] {n} test(s) - could not run ({tool} not on PATH; "
    "install it for {feature}).\n{nodeids}"
)
#: A worker's sidecar the controller could not read: the union is short, and a
#: short count that reads as complete is the failure this register exists to stop.
PEER_WARNING = (
    "[loregarden tests] {n} worker record(s) could not be read, so the count "
    "below is short; re-run the suite."
)


def _sidecar_path() -> Path | None:
    """Where this process writes, or None when nothing asked for a record."""
    raw = os.environ.get(SIDECAR_ENV)
    if not raw:
        return None
    path = Path(raw)
    worker = os.environ.get(WORKER_ENV)
    return path.with_suffix(f".{worker}{path.suffix}") if worker else path


def _shard_count() -> int | None:
    """How many shards this run has, or None when nothing said."""
    raw = os.environ.get(SHARDS_ENV, "")
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


def _write_sidecar(records: list[dict[str, str]]) -> str | None:
    """Write the record, or say why it could not be written.

    Written whether or not anything could not run: an absent file and a zero
    are different answers, and the reader is required to tell them apart.
    """
    path = _sidecar_path()
    if path is None:
        return None
    payload = {
        "schema_version": SCHEMA_VERSION,
        "worker": os.environ.get(WORKER_ENV, ""),
        "shard": os.environ.get(SHARD_ENV, ""),
        "of": _shard_count(),
        "total": len(records),
        "records": records,
    }
    try:
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        return f"{SIDECAR_WARNING.format(var=SIDECAR_ENV)}\nTried to write {path}: {exc}."
    return None


def _peer_records() -> tuple[list[dict[str, str]], list[str]]:
    """Every xdist worker's records, and the files that could not be read."""
    raw = os.environ.get(SIDECAR_ENV)
    if not raw:
        return [], []
    base = Path(raw)
    found: list[dict[str, str]] = []
    unreadable: list[str] = []
    for peer in sorted(base.parent.glob(f"{base.stem}.*{base.suffix}")):
        try:
            payload = json.loads(peer.read_text(encoding="utf-8"))
            found.extend(payload["records"])
        except (OSError, ValueError, KeyError, TypeError):
            unreadable.append(str(peer))
    return found, unreadable


def _escalate(session: Any) -> None:
    """Make the run unavailable, unless it already has a verdict of its own."""
    if getattr(session, "exitstatus", 0) == 0:
        session.exitstatus = EX_UNAVAILABLE


def register_expect_mode(config: Any) -> None:
    """Refuse a value this cannot read before the suite runs, not after.

    `expect_optional_tools` raises on any value but ``1``, and its only other
    caller is `_report`, which `pytest_sessionfinish` reaches only when at
    least one site could not run. So on a green run — nearly every run — an
    unreadable value (`=true` is the obvious way in from YAML) was accepted in
    silence and expect mode was simply off, which is this ticket's own shape
    one layer down: a gate that examined nothing reads like a gate that
    passed. Asked here as well, a misread variable fails before the suite
    spends an hour on a run whose expect mode was off.

    Re-raised as `pytest.UsageError` because that is how pytest says a run was
    configured wrongly: one line naming the variable and the value it takes,
    and exit 4. A bare `ValueError` out of a configure hook is an
    INTERNALERROR with a traceback, which reads as a broken harness rather
    than as a variable the operator set.
    """
    try:
        toolchain.expect_optional_tools()
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    """Record what could not run, then escalate it only if this run demands the tools."""
    # Asked unconditionally, not only on the could-not-run path below: a
    # finished session must refuse a value it cannot read whether or not
    # anything was skipped. `pytest_configure` asks the same question first.
    expecting = toolchain.expect_optional_tools()
    records = [dict(record, outcome=COULD_NOT_RUN) for record in toolchain.could_not_run_records()]
    problem = _write_sidecar(records)
    if problem is not None:
        print(problem)
        _escalate(session)
    if os.environ.get(WORKER_ENV):
        # The controller reports for the whole run; a worker's status is not it.
        return
    peers, unreadable = _peer_records()
    if unreadable:
        print(
            PEER_WARNING.format(n=len(unreadable)) + f"\nCould not read: {', '.join(unreadable)}."
        )
        _escalate(session)
    everything = records + peers
    if not everything:
        return
    _report(session, everything, expecting=expecting)


def _report(session: Any, records: list[dict[str, str]], *, expecting: bool) -> None:
    """Print the summary and one line per site, then escalate if expect mode is on."""
    outranked = expecting and getattr(session, "exitstatus", 0) not in (0, EX_UNAVAILABLE)
    if outranked:
        head = OUTRANKED_SUMMARY.format(n=len(records))
    elif expecting:
        head = EXPECTED_SUMMARY.format(n=len(records), var=toolchain.EXPECT_ENV)
    else:
        head = COULD_NOT_RUN_SUMMARY.format(n=len(records), var=toolchain.EXPECT_ENV)
    print(head)
    for (tool, feature), nodeids in _by_tool(records).items():
        print(
            SITE_MESSAGE.format(
                n=len(nodeids),
                tool=tool,
                feature=feature,
                nodeids="\n".join(f"  {nodeid}" for nodeid in nodeids),
            )
        )
    if expecting and not outranked:
        _escalate(session)


def _by_tool(records: list[dict[str, str]]) -> dict[tuple[str, str], list[str]]:
    """Node ids grouped by the tool and feature they lost, first seen first.

    Grouped rather than one message per record because a node id is about 90
    characters on its own: a per-record line in the shape above cannot open
    within the 140-character row whatever the wording, while a per-TOOL line
    can, and every node id is still named one per continuation line.
    """
    grouped: dict[tuple[str, str], list[str]] = {}
    for record in records:
        grouped.setdefault((record["tool"], record["feature"]), []).append(record["nodeid"])
    return grouped


# -- the three fixtures a site uses to demand its optional tool ----------------------
#
# One per tool, imported by `conftest.py` so every module can `usefixtures` them.
# The node id is the fixture's to supply: a module-level `pytestmark` has none,
# and converting those sites to `usefixtures` is what gives each record a
# subject a person can go and run.


@pytest.fixture(name="needs_tmux")
def needs_tmux_fixture(request):
    toolchain.need_optional_commands(
        request.node.nodeid, "tmux", feature="the tmux transport for detached runs"
    )


@pytest.fixture(name="needs_bash")
def needs_bash_fixture(request):
    toolchain.need_optional_commands(
        request.node.nodeid, "bash", feature="the shell scripts this suite drives"
    )


@pytest.fixture(name="needs_ssh_keygen")
def needs_ssh_keygen_fixture(request):
    toolchain.need_optional_commands(
        request.node.nodeid, "ssh-keygen", feature="a signing key for the signing guards"
    )
