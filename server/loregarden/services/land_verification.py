"""Prove the tree a land would publish before its ref moves (lg-milestone-that-1238).

Two tickets reached `state=done` with their tests landed on `main` and their
implementations never written, and nothing noticed: the gate and the review
lanes had passed, the merge was clean, and a clean merge of a red tree is still
a clean merge. Nothing in the landing path had ever run a test.

So the landing asks. `git_merge_noco.merge_tips` separates the `commit-tree`
that writes the candidate merge from the `update-ref` that publishes it, and the
verification goes in that gap: the configured commands run against the candidate
and a refusal means the ref never moves. "Nothing red is published" then holds by
construction rather than by ordering discipline somewhere further out.

Three verdicts, not two, and the third is the one that earns its keep. It
passed; it ran and failed; it never ran. Reporting a verification that could not
run as a failing suite sends a person after a red suite that does not exist and
leaves the broken machine broken, which is why `GateOutcome.UNAVAILABLE` exists
and why `gate_runner.GATE_EX_UNAVAILABLE` is imported here rather than spelled
again. A timeout, a missing toolchain, a command that cannot be parsed and a
lease that could not be had are all that third verdict, and every one of them
refuses the land.

The tree verified is a detached worktree cut at the candidate, and deliberately
NOT the ticket's refreshed worktree. That tree can hold uncommitted agent
leftovers — the orchestrator sweeps the working tree, so leftovers are ordinary
— and the leftover can be the very implementation whose absence this exists to
catch. A false-pass channel is exactly what this module is about.

What it is NOT: hardcoded to pytest. The commands are per workspace
(`GitAutomationConfig.land_verify_commands`) because this control plane is
workspace-agnostic, and an empty list is the off state. A workspace with none
configured lands exactly as it did before, and says so on the result rather than
passing silently.
"""

from __future__ import annotations

import logging
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from loregarden.models.domain import (
    DockerFootprint,
    GateOutcome,
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
    Workspace,
)
from loregarden.services.artifact_service import BLOCKING_ISSUE_INLINE_LIMIT
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.capacity.capacity_environment import REPO_ROOT_ENV, grant_environment
from loregarden.services.capacity.capacity_line import OrchestrationLeaseKeepAlive
from loregarden.services.capacity.capacity_progress import PROGRESS_ENV, LeaseProgress, ProgressSync
from loregarden.services.capacity.docker_capacity import CLASS_WEIGHTS, resolve_weights
from loregarden.services.capacity.host_pressure import sample_host
from loregarden.services.capacity.time_extension import Deadline
from loregarden.services.command_never_started import never_started
from loregarden.services.fix_coverage_proof import (
    blocking_issue_line,
    coverage_check_command,
    stale_records,
)
from loregarden.services.gates.gate_capacity import (
    GateCapacityUnavailable,
    GateLease,
    acquire_gate_capacity,
)
from loregarden.services.gates.gate_runner import GATE_EX_UNAVAILABLE, strip_ansi
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.git.git_subprocess import run_git, scrubbed_git_env
from loregarden.services.land_verify_checkouts import LAND_VERIFY_HOLDER_PREFIX
from loregarden.services.land_verify_inputs import InputParts, verification_inputs
from loregarden.services.land_verify_label import LAND_VERIFY_TRANSITION
from loregarden.services.signal_relay import EXIT_TIMED_OUT
from loregarden.services.target_branch import target_branch_name
from loregarden.services.tree_fix_section import (
    CandidateSection,
    candidate_fix_section,
    records_body,
    ticket_fix_section,
)
from loregarden.services.tree_preparation import prepare_tree, throwaway_tree
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: What `landing._block_message` writes in front of this refusal's first line.
#: It lives here, and `landing` formats it from here, because it is spent out of
#: the same two budgets as the words after it and there must not be two answers
#: to "how long is the lead?". It already names both branches and says the land
#: did not happen, which is most of what the teaser has to say.
LAND_BLOCK_LEAD = "Could not land {branch} on {target}: "

#: How long the configured commands get, in total. A land verification is a
#: suite — two files of this repo's own take 118s — so this is not the gates'
#: 300s. A timeout REFUSES: a mitigation that let the land through on expiry
#: would remove the guard exactly when the suite is slowest. It was 1800 under a
#: 4-cpu grant; `heavy` is 3 now, and a verification may have a second one beside it.
#: Past it, a command still reporting progress goes on (`capacity/time_extension.py`).
LAND_VERIFY_TIMEOUT_SECONDS = 2700

#: How long the capacity lease is held for, with the same reasoning.
_LEASE_TTL_SECONDS = LAND_VERIFY_TIMEOUT_SECONDS + 300


#: Where the configured commands learn what the land adds: the target's tip,
#: which is the candidate merge's first parent. `server-tests.sh` reads it as
#: the base of `select_pytest_targets.py`, so a landing runs the tests its diff
#: can break rather than all of them. A full suite under a 4-cpu grant on a busy
#: machine ran past `LAND_VERIFY_TIMEOUT_SECONDS`; lg-milestone-that-2250 was
#: refused seven times in a row on 2026-11-06, every refusal a timeout.
LAND_BASE_ENV = "LOREGARDEN_TESTS_BASE"

#: AC14's inline excerpt: at most the LAST twenty lines. A suite puts its
#: platform banner, its rootdir and its plugin list first and what failed last,
#: so a head slice spends the one budget an operator reads on the least
#: informative lines in the run.
_INLINE_OUTPUT_LINES = 20

#: The teaser `TicketAttention` renders (`TEASER_CHARS`). The first line has to
#: stand alone inside it, and the longest live branch-plus-target pair is 99
#: characters, so the verdicts below are short on purpose.
_TEASER_CHARS = 140

#: The verdict's own words, kept to what the teaser can afford. "never ran" and
#: "failed" route to different people, so they must not read the same.
_FAILED_VERDICT = "the tests failed"

#: Exits of a command a signal ended: SIGINT, SIGKILL, SIGTERM, as a shell
#: reports them. `Popen` reports its own child's as a negative number instead.
KILLED_BY_SIGNAL = frozenset({130, 137, 143})
#: POSIX shell exit statuses for a command that was not executable (126) or not
#: found (127). Only the shell sets them, and no test runner this control plane
#: drives exits with either, so a verify command ending with one never ran its
#: suite to a verdict.
SHELL_COULD_NOT_RUN = frozenset({126, 127})
_UNAVAILABLE_VERDICT = "the tests never ran"


@dataclass(frozen=True)
class VerifyOutcome:
    """What the configured commands said about one candidate merge commit.

    `outcome` is the existing `GateOutcome` rather than a second vocabulary for
    the same four answers: PASSED, FAILED, UNAVAILABLE for could-not-run, and
    DISABLED for a workspace that configured nothing. `ok` and `outcome` are
    both carried because they answer different questions — DISABLED is ok and
    did not pass, and collapsing the two is how "nothing ran" starts reading as
    "it passed".
    """

    ok: bool
    outcome: GateOutcome
    #: The command this verdict is about: the one that failed, or "" when none
    #: ran or all of them passed.
    command: str = ""
    #: Its exit status, or None when no command got as far as exiting.
    exit_code: int | None = None
    #: The FULL output, not the excerpt. AC14's artifact is what this is for; a
    #: tail kept in its place leaves the operator the same twenty lines twice.
    output: str = ""
    #: The operator's words, sized for `ticket.blocking_issues`.
    detail: str = ""
    #: Whether this verdict is about a command the verifier itself constructed as
    #: deterministic — today only the fix-coverage proof. Carried so a reader can
    #: ask "was this the proof?" of the flag rather than of the command's text
    #: (`publish_refusal.refusal_from`).
    deterministic: bool = False
    #: It ran and was red while the host was at its limit.
    host_at_limit: bool = False

    @property
    def in_doubt(self) -> bool:
        """A red that may be the machine's: worth one more run before anyone acts on it.

        A suite that stops itself with ``timeout`` exits 124 with most of its tests
        unrun. blob-procedural-sdf-14's was cut off at 300s, still passing, and two
        repair agents were sent to fix it (2026-12-31).
        """
        return self.host_at_limit or (
            self.outcome is GateOutcome.FAILED and self.exit_code == EXIT_TIMED_OUT
        )

    @property
    def agent_fixable(self) -> bool:
        """Whether this refusal is the code's to fix, so a repair turn may take it.

        FAILED and nothing else: UNAVAILABLE, a timeout and a missing tool are
        facts about the machine that no agent can change. The exit code is read
        too, because receipts written before `SHELL_COULD_NOT_RUN` was
        classified recorded a missing tool as FAILED, and a retry at unchanged
        tips replays exactly that receipt.
        """
        return self.outcome is GateOutcome.FAILED and self.exit_code not in SHELL_COULD_NOT_RUN


@dataclass(frozen=True)
class _Coverage:
    """The PR text a candidate must prove its fix coverage for, and the title it goes under.

    ``widen`` is set for a landing, whose body is the ticket's own block and the
    blocks of the done tickets whose records this candidate can break — a set
    only the candidate's own diff answers, so it is assembled in the cut tree
    (`tree_fix_section.candidate_fix_section`). A publish passes its whole PR
    body through and widens nothing: that body already carries every bug in the
    tree (`tree_fix_section.tree_fix_section`).
    """

    title: str
    body: str
    widen: bool = False


@dataclass(frozen=True)
class LandVerifier:
    """The `merge_tips` verifier for one ticket, and what to say if it checked nothing.

    Callable, so it is the `verify` keyword with no adapter in between, and it
    carries `note` so `land_ticket` can report an unverified land as unverified
    without resolving the workspace's configuration a second time.

    It also keeps the verdict it produced, so the receipt has ONE writer and
    that writer is in `land_ticket` (lg-milestone-that-1419). `merge_tips` calls
    `verify` only when a candidate merge exists, so a writer inside the callback
    would miss exactly the landings that produced no verdict at all — the
    landings nobody verified, which is the subject of that ticket. The verdict
    therefore rides back here and `land_ticket` records it on its way out.
    """

    note: str
    verify: Callable[[str], VerifyOutcome]
    #: What the verdict depends on besides the tips (`land_verify_inputs`),
    #: read when the verifier was built, before anything ran: the receipt files
    #: it so a refusal stands only while these are unchanged. Empty when no
    #: verification is configured, which never refuses.
    inputs: InputParts = field(default_factory=dict, compare=False)
    #: Every (candidate, verdict) this verifier produced, in order. A list
    #: because the dataclass is frozen and the verdict is only known once
    #: `merge_tips` has written the candidate; `compare=False` so an accumulated
    #: verdict never changes what two verifiers compare as.
    verdicts: list[tuple[str, VerifyOutcome]] = field(default_factory=list, compare=False)

    def __call__(self, candidate: str) -> VerifyOutcome:
        outcome = self.verify(candidate)
        self.verdicts.append((candidate, outcome))
        return outcome

    @property
    def verdict(self) -> tuple[str, VerifyOutcome] | None:
        """The candidate and verdict this verifier last gave, or None if it was
        never asked — a landing `merge_tips` had nothing to verify."""
        return self.verdicts[-1] if self.verdicts else None


def land_verifier(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    fix_coverage: str | None = None,
) -> LandVerifier:
    """The verification this ticket's land must pass, as `merge_tips` wants it.

    Resolves the workspace's (and the ticket's) configuration once, here, so the
    candidate-shaped callback it returns needs nothing but a sha.

    ``fix_coverage`` is the PR text whose "Fix coverage" section the candidate
    must prove (`fix_coverage_proof`): a publish passes its whole PR body; a
    landing passes nothing and proves the ticket's own block.
    """
    automation = resolve_git_automation(workspace, ticket)
    repo_root = resolve_workspace_root(workspace)
    branch = resolve_ticket_branch(ticket)
    target = target_branch_name(session, ticket, workspace)
    lead = len(LAND_BLOCK_LEAD.format(branch=branch, target=target))

    if not automation.land_verify_commands:
        # Off, and never silently: the land goes through exactly as it did
        # before this module existed, and the result says nobody checked it.
        # That is the whole of the off state — there is deliberately no boolean
        # beside the list, because a switch that can be turned off is a
        # per-workspace way to make the guard untrue.
        note = "no land verification is configured for this workspace"
        return LandVerifier(
            note=note,
            verify=lambda _candidate: VerifyOutcome(
                ok=True, outcome=GateOutcome.DISABLED, detail=note
            ),
        )

    own = ticket_fix_section(session, ticket)
    coverage = _Coverage(
        title=f"{ticket.external_id}: {ticket.title}",
        body=own if fix_coverage is None else fix_coverage,
        widen=fix_coverage is None,
    )
    inputs = verification_inputs(
        workspace,
        repo_root,
        commands=automation.land_verify_commands,
        footprint=str(automation.land_verify_capacity_footprint),
        coverage_body=(
            _coverage_inputs(session, ticket, workspace) if fix_coverage is None else fix_coverage
        ),
    )

    def verify(candidate: str) -> VerifyOutcome:
        outcome = _verify_candidate(
            session,
            ticket,
            workspace,
            repo_root=repo_root,
            candidate=candidate,
            commands=automation.land_verify_commands,
            footprint=automation.land_verify_capacity_footprint,
            lead=lead,
            coverage=coverage,
        )
        return outcome

    return LandVerifier(note="", verify=verify, inputs=inputs)


def current_inputs(session: Session, ticket: Ticket, workspace: Workspace) -> InputParts:
    """What a landing of ``ticket`` would be verified against now, read without running it.

    The same inputs `land_verifier` files on the receipt of a landing (whose
    fix coverage is always the ticket's own); empty when the workspace verifies
    nothing, where no refusal can exist to compare against.
    """
    automation = resolve_git_automation(workspace, ticket)
    if not automation.land_verify_commands:
        return {}
    return verification_inputs(
        workspace,
        resolve_workspace_root(workspace),
        commands=automation.land_verify_commands,
        footprint=str(automation.land_verify_capacity_footprint),
        coverage_body=_coverage_inputs(session, ticket, workspace),
    )


def _coverage_inputs(session: Session, ticket: Ticket, workspace: Workspace) -> str:
    """The fix-coverage text a refusal's digest covers, read without a candidate.

    `land_verifier` and `current_inputs` are a MATCHED PAIR: a digest the two
    compute differently makes every refusal clear itself on the next read and the
    guard silently does nothing. So neither reads the candidate-narrowed body
    that is actually proved (which needs a diff, and so a candidate): both read
    the ticket's own block plus EVERY done bug's record in the workspace.

    That is sound and complete for what the digest is for. Which records a
    candidate can break is fixed while its tips are fixed, and the refusal is
    already keyed on the tips; what can change underneath it is the records
    themselves, and correcting any one of them moves this digest. It errs
    towards clearing a refusal — a correction to an unrelated record earns the
    landing another attempt — which is the safe direction: the alternative is a
    tree frozen on a record nobody can clear.
    """
    return ticket_fix_section(session, ticket) + records_body(session, workspace)


AMBIENT_SELECTION_OVERRIDES = ("LOREGARDEN_FULL_TESTS", "LOREGARDEN_CLI_ADAPTER")
"""Ambient names that make a verify command do something the landing did not ask for.

A landing names its own selection through `LAND_BASE_ENV`, which `server-tests.sh`
narrows on — but `LOREGARDEN_FULL_TESTS` beats it in the same script, so a landing
started from a shell (or a pre-push hook) that set it runs all 24,000 tests inside
the 901s land deadline instead of the handful its diff reaches.
`LOREGARDEN_CLI_ADAPTER` is pytest's own stub (`conftest.force_local_cli_adapter`),
set with `monkeypatch.setenv` and therefore in `os.environ` for every subprocess a
test spawns; the nested run reads it before import, so `settings.cli_adapter` comes
up `local` where the real one ships `claude`. lg-carry-product-3384.
"""


AMBIENT_PYTHON_ENV = ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "POETRY_ACTIVE")
"""Names that bind a child to the interpreter loregarden itself runs in.

The server, and every `loregarden-cli.sh` call, runs inside
`loregarden/server/.venv`, so `VIRTUAL_ENV` is in the ambient environment of
every land verification it starts — including another workspace's. Poetry
honours an activated environment over the project's own, so loremaker's
`poetry run python run_tests.py` ran under loregarden's Python 3.11 venv and
died in `pytest_django._setup_django` before collecting a test, failing the
landing of `lmkr-deployment-primitives-90` on exit 201 with nothing wrong in
the tree. Each checkout resolves its own toolchain from its own root (
loregarden's `resolve_server_runner`, loremaker's `hook-env.sh`), so dropping
these leaves every gate command the environment it would have on a clean shell.
"""


def _without_venv_bin(path: str, venv: str | None) -> str:
    """``path`` minus the active venv's ``bin``, so `python` is not that venv's either."""
    if not venv:
        return path
    unwanted = {str(Path(venv) / "bin"), str(Path(venv) / "Scripts")}
    return os.pathsep.join(part for part in path.split(os.pathsep) if part not in unwanted)


def _verify_base_env() -> dict[str, str]:
    """The ambient environment minus what names a checkout, a run, or an interpreter
    other than this one."""
    env = scrubbed_git_env()
    env.pop(REPO_ROOT_ENV, None)
    for name in AMBIENT_SELECTION_OVERRIDES:
        env.pop(name, None)
    venv = env.get("VIRTUAL_ENV")
    for name in AMBIENT_PYTHON_ENV:
        env.pop(name, None)
    if "PATH" in env:
        env["PATH"] = _without_venv_bin(env["PATH"], venv)
    return env


def run_verify_command(
    command: str,
    cwd: Path,
    *,
    footprint: DockerFootprint,
    extra_env: dict[str, str] | None = None,
    deterministic: bool = False,
) -> VerifyOutcome:
    """Run one configured command in `cwd` and classify how it ended.

    `shlex.split` raises on an unterminated quote and yields `[]` for a blank
    string, which `subprocess.Popen` turns into IndexError. Both are commands that
    examined nothing, so both are UNAVAILABLE: "nothing to do" is not a pass,
    and letting either raise takes the landing down with no block message at
    all.

    `footprint` is the size the verification was granted, and it reaches the
    command as `LOREGARDEN_CAPACITY_CPUS` / `_WORKERS` — the same two variables
    every other held command on this machine reads to size its own `-n` /
    `--maxWorkers` — and as `PYTEST_XDIST_AUTO_NUM_WORKERS`, so a command
    configured as `pytest -n auto` starts the granted count rather than one
    worker per core. The *lease* for it is held by `_verify_candidate` around the
    whole command list, because that is where the session is and because the
    verification is one unit of host load rather than one per command.

    The environment is scrubbed of git's repo bindings. `GIT_DIR` beats `cwd`
    for every git process beneath it, and loregarden runs inside hooks that
    export it, so a configured command that resolves its own scope through git —
    which is every test selector this repo has — would otherwise read the shared
    checkout and exit 0: a pass over a tree nobody read, which is the channel
    this module closes.

    `LOREGARDEN_REPO_ROOT` is dropped for the same reason. The server exports
    it pointing at the primary checkout, and a loregarden test that scans the
    tree resolves `settings.repo_root` from it, so it read main and failed a
    ticket whose own checkout passed (lg-code-knowledge-1335). Unset, the
    child finds the checkout it runs in.

    `extra_env` is what `_verify_candidate` adds for this landing: the diff
    base (`LAND_BASE_ENV`) and the progress file the lease copies
    (`PROGRESS_ENV`).

    `deterministic` says this verifier built the command itself and knows its
    red says something about the code whatever the host was doing — today only
    the fix-coverage proof, a one-second stdlib script that reads files. It
    defaults to OFF, so a configured suite keeps the host-pressure excuse
    (`_failed`): a suite genuinely can be made red by a loaded host. The flag is
    passed down beside the command rather than matched against its text, because
    a guard keyed on how a fact was rendered is this ticket's own recurring
    error — a configured suite whose argv happens to name the proof script is
    still a suite (lg-carry-product-3506).
    """
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            detail=f"the command could not be parsed: {exc}",
        )
    if not argv:
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            detail="the command is empty, so nothing examined the tree",
        )
    cpus, _memory_mb = resolve_weights(footprint) if footprint in CLASS_WEIGHTS else (0.0, 0)
    granted = grant_environment(cpus) if cpus > 0 else {}
    try:
        returncode, raw_output = _run_to_deadline(
            argv,
            cwd=cwd,
            env={**_verify_base_env(), **granted, **(extra_env or {})},
            progress=Path(extra_env[PROGRESS_ENV]) if PROGRESS_ENV in (extra_env or {}) else None,
        )
    except OSError as exc:
        # Not on PATH, or there and not executable. A fact about the machine,
        # not a claim about the code.
        return VerifyOutcome(
            ok=False, outcome=GateOutcome.UNAVAILABLE, command=command, detail=str(exc)
        )

    # The whole of it is carried: the excerpt is cut later, from the end, and the
    # artifact wants all of it.
    output = strip_ansi(decode_output(raw_output))
    if returncode is None:
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            output=output,
            detail=(
                f"the command timed out after {LAND_VERIFY_TIMEOUT_SECONDS}s "
                "and had stopped reporting progress, so "
                "nothing it would have found is known"
            ),
        )
    if returncode == GATE_EX_UNAVAILABLE:
        # The command ran and said it could not do its job. Same number and same
        # meaning as the transition gates use, imported rather than re-spelled.
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            exit_code=returncode,
            output=output,
            detail="the command reported that it could not run",
        )
    if returncode in SHELL_COULD_NOT_RUN:
        # The shell's own "command not found" / "not executable", passed out by
        # a script whose inner tool is missing. A fact about the machine: it
        # routes to a person, never to the repair turn a FAILED verdict arms —
        # lmkr-execution-leaves-13 was "the tests failed" on exit 127.
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            exit_code=returncode,
            output=output,
            detail=f"exit {returncode}: a command it runs was not found or not executable",
        )
    if returncode < 0 or returncode in KILLED_BY_SIGNAL:
        # Someone stopped it: a restart, a reaper, the memory killer. A suite
        # that passed all 5 steps and was then sent SIGTERM came back "exit -15,
        # the tests failed" and filed a card (lg-code-knowledge-273, 2026-12-26).
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            exit_code=returncode,
            output=output,
            detail=f"exit {returncode}: it was killed by a signal before it could answer",
        )
    missing = never_started(argv, output) if returncode != 0 else None
    if missing is not None:
        # The runner itself did not load, so no test ran: a fact about the
        # install, routed to a person, never to the repair turn FAILED arms
        # (lg-build-verification-2758 was "the tests failed" on a missing jest).
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            exit_code=returncode,
            output=output,
            detail=f"exit {returncode}: {missing}, so no test ran",
        )
    if returncode != 0:
        return _failed(command, returncode, output, deterministic=deterministic)
    return VerifyOutcome(
        ok=True,
        outcome=GateOutcome.PASSED,
        command=command,
        exit_code=0,
        output=output,
        deterministic=deterministic,
    )


def _failed(
    command: str, returncode: int, output: str, *, deterministic: bool = False
) -> VerifyOutcome:
    """A red, FAILED unless the host was past its limit when it ended.

    `capacity run` already reads a red taken at the host's limit as the
    machine's (`capacity_run.classify_end`); this verifier never asked, so a
    suite whose wall-clock budgets ran out at load 21 per cpu came back as "the
    tests failed" and filed a publish card naming the code three times
    (lg-carry-product-817). It still refuses — nothing unverified lands — but as
    UNAVAILABLE, which routes to a person rather than arming a repair turn
    against code that may be fine, and says what the host read.

    `deterministic` turns the excuse off for a command this verifier itself
    constructed as a file-reading script. At 14:20 on 2026-12-24 the blanket
    reading turned cut 98586a06910a's fix-coverage refusal into UNAVAILABLE,
    which strips `agent_fixable` and makes the failure unroutable to any repair
    turn: one of the seven cuts escaped routing because the machine was busy.
    """
    reading = sample_host()
    if reading.at_limit and not deterministic:
        return VerifyOutcome(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            command=command,
            exit_code=returncode,
            output=output,
            detail=(
                f"exit {returncode} while the host was at its limit ({reading.describe()}), "
                "so the red says nothing about the code"
            ),
            host_at_limit=True,
        )
    return VerifyOutcome(
        ok=False,
        outcome=GateOutcome.FAILED,
        command=command,
        exit_code=returncode,
        output=output,
        deterministic=deterministic,
    )


def decode_output(raw: bytes) -> str:
    """What a verification command wrote, as text a person can read. Never raises.

    The pipe is read as bytes and decoded here, in the function whose callers
    already hold a `VerifyOutcome`, so no decode can escape between the command
    and its verdict. A suite that prints one byte that is not UTF-8 (a raw byte
    in a test, a latin-1 tool on stderr, a filename in another encoding) once
    raised `UnicodeDecodeError` inside a strict text-mode read, a fourth exit
    beside the three verdicts that took the landing down with none of them
    (lg-milestone-that-1421). The verdict is the exit status's to decide, so a
    bad byte costs one replacement character and never the output around it.
    """
    return raw.decode("utf-8", errors="replace")


def _run_to_deadline(
    argv: list[str], *, cwd: Path, env: dict[str, str], progress: Path | None = None
) -> tuple[int | None, bytes]:
    """Run `argv` to `LAND_VERIFY_TIMEOUT_SECONDS`: (exit code, output), code None on timeout.

    Its own session, so a timeout ends the whole tree. `subprocess.run` kills
    only the direct child, which here is `uv run`; pytest and its xdist workers
    outlived it and kept running on a machine already too full for them, under
    the retry that followed (lg-milestone-that-2196, 2026-11-05).

    What the command printed before the deadline is kept, because it is the only
    record of how far it got. The retried `communicate` returns everything read
    so far. The output stays bytes until `decode_output`.

    At the deadline a command that reported to ``progress`` or printed something
    recently is slow, not hung, so it goes on until it finishes or goes quiet
    (`time_extension.Deadline`).
    """
    deadline = Deadline(progress, limit=LAND_VERIFY_TIMEOUT_SECONDS)
    with subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=env,
        # One stream, in the order it was written. Captured apart and joined
        # stdout-first, `uv run`'s setup lines (stderr, written before pytest
        # started) landed after pytest's summary, and the block's tail read
        # "Installed 68 packages" instead of naming the failing tests.
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        while True:
            try:
                # Reads the pipe to EOF, so a suite writing a megabyte cannot fill a
                # buffer and deadlock.
                output, _ = process.communicate(timeout=deadline.next_look())
                break
            except subprocess.TimeoutExpired as exc:
                if not deadline.goes_on(printed=len(exc.output or b"")):
                    _kill_session(process)
                    return None, _drain(process)
    return process.returncode, output or b""


#: How long a killed tree gets to close its end of the pipe. Only a process that
#: left the session on purpose can still hold it.
_DRAIN_SECONDS = 10


def _kill_session(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (
        ProcessLookupError
    ):  # silent-ok: the whole session already exited; nothing is left to stop
        pass


def _drain(process: subprocess.Popen[bytes]) -> bytes:
    try:
        output, _ = process.communicate(timeout=_DRAIN_SECONDS)
    except subprocess.TimeoutExpired as held:
        # Something started its own session and still holds the pipe. Keep what
        # was read; the session itself is dead, so the land is refused either way.
        logger.warning(
            "land verification: a process outside the killed session still holds "
            "the output pipe of %s",
            process.args,
        )
        return held.output or b""
    return output or b""


def _scratch_tmp() -> Path:
    return Path(os.environ.get("TMPDIR") or tempfile.gettempdir())


def _scratch_preflight(repo_root: Path) -> VerifyOutcome | None:
    """Reap this repository's abandoned temps, then refuse a short volume.

    Runs before `throwaway_tree` and before the capacity lease. Exit 69 from
    this check is `GateOutcome.UNAVAILABLE`, the same mapping a suite command
    already uses for that code.
    """
    tmp = _scratch_tmp()
    scripts = Path(__file__).resolve().parents[3] / ".lefthook" / "scripts"
    reaper = scripts / "reap-pytest-temps.sh"
    checker = scripts / "scratch_space.py"
    if reaper.is_file():
        reaped = subprocess.run(  # noqa: S603 — a fixed script in this repository
            [str(reaper), str(tmp)],
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        if reaped.returncode != 0:
            logger.warning(
                "land verification: scratch reaper failed on %s: %s",
                tmp,
                (reaped.stderr or reaped.stdout).strip(),
            )
    else:
        logger.warning("land verification: no scratch reaper at %s", reaper)
    if not checker.is_file():
        logger.warning("land verification: no scratch space check at %s", checker)
        return None
    checked = subprocess.run(  # noqa: S603 — a fixed script in this repository
        [
            sys.executable,
            str(checker),
            "check",
            "--repo",
            str(repo_root),
            "--path",
            str(tmp),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if checked.returncode == 0:
        return None
    text = (checked.stderr or checked.stdout).strip()
    return VerifyOutcome(
        ok=False,
        outcome=GateOutcome.UNAVAILABLE,
        exit_code=GATE_EX_UNAVAILABLE,
        output=text,
        detail=text,
    )


def _verify_candidate(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    repo_root: Path,
    candidate: str,
    commands: list[str],
    footprint: DockerFootprint,
    lead: int,
    coverage: _Coverage,
) -> VerifyOutcome:
    """Run every configured command against `candidate`, stopping at the first refusal.

    The list is an ordered set a workspace chose — a fast check, then the suite
    — so a runner that reads only the first entry verifies the cheap half of it,
    and one that lets a later pass overwrite an earlier failure verifies none of
    it. The first command that does not pass decides.

    The checkout is cut in a holder whose lock this process holds until it
    returns (`temp_holders.held_holder`): a process killed before its `finally`
    removes the checkout leaves the lock free, and the reconcile pass reclaims
    the checkout and its registration by it (lg-workflow-integrity-3252).
    """
    refused = _scratch_preflight(repo_root)
    if refused is not None:
        return _refusal(refused, lead=lead)
    # Prepared inside `_verify_in`, under the lease the suite holds, not here.
    with throwaway_tree(
        repo_root,
        candidate,
        prefix=LAND_VERIFY_HOLDER_PREFIX,
        workspace=workspace,
        prepare=False,
    ) as cut:
        if cut.path is None or cut.holder is None:
            return _refusal(
                VerifyOutcome(ok=False, outcome=GateOutcome.UNAVAILABLE, detail=cut.refusal),
                lead=lead,
            )
        return _verify_in(
            session,
            ticket,
            workspace,
            holder=cut.holder,
            tree=cut.path,
            repo_root=repo_root,
            candidate=candidate,
            commands=commands,
            footprint=footprint,
            lead=lead,
            coverage=coverage,
        )


def _verify_in(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    holder: Path,
    tree: Path,
    repo_root: Path,
    candidate: str,
    commands: list[str],
    footprint: DockerFootprint,
    lead: int,
    coverage: _Coverage,
) -> VerifyOutcome:
    """`_verify_candidate` in the tree it cut; `throwaway_tree` removes both."""
    try:
        # A passing verdict carries the last command it ran and the output of
        # every one of them. `VerifyOutcome(ok=True, outcome=PASSED)` on its own
        # was enough while only refusals were ever recorded; the receipt answers
        # "what did the suite say?", not merely "did it pass?"
        # (lg-milestone-that-1419).
        said: list[str] = []
        ran = ""
        progress = holder / "progress.json"
        # Pin the subprocess's repo root to `tree`: the server's own ambient
        # LOREGARDEN_REPO_ROOT would otherwise be inherited and win over cwd in
        # server/tests/repo_paths.find_repo_root, pointing this landing worktree's
        # rerun at the primary checkout's fixtures instead of its own.
        extra_env = {PROGRESS_ENV: str(progress), "LOREGARDEN_REPO_ROOT": str(tree)}
        base = _land_base(repo_root, candidate)
        if base:
            extra_env[LAND_BASE_ENV] = base
        orchestration_run_id = _driving_orchestration_id(session, ticket)
        with (
            _keeping_alive(session, orchestration_run_id),
            _holding(
                session,
                ticket,
                workspace,
                footprint,
                candidate=candidate,
                orchestration_run_id=orchestration_run_id,
            ) as lease,
            _syncing_progress(session, lease, progress),
        ):
            # What a ticket tree gets (`tree_preparation`), installed under the
            # lease the suite holds. A suite run without it reports `No module
            # named …` or a missing `node_modules` as a test failure, which is a
            # refusal no agent can fix (84 of 84 loregarden landings from
            # 2026-11-02, before the dependencies were linked here).
            _announce(progress, "installing the tree's environments")
            environment = prepare_tree(repo_root, tree, workspace)
            if not environment.ok:
                return _refusal(
                    VerifyOutcome(
                        ok=False,
                        outcome=GateOutcome.UNAVAILABLE,
                        detail=environment.describe_failure(),
                    ),
                    lead=lead,
                )
            # The fix-coverage proof first: it reads files and takes a second,
            # and its finding is the cheapest refusal to act on. Its body is the
            # ticket's own block plus the done tickets' records THIS candidate
            # can break, which needs the candidate's own diff and so is assembled
            # here, in its cut tree, rather than in `land_verifier`.
            section = _coverage_body(session, ticket, workspace, coverage, tree=tree, base=base)
            if section.refusal:
                return _refusal(
                    VerifyOutcome(
                        ok=False,
                        outcome=GateOutcome.UNAVAILABLE,
                        detail=section.refusal,
                        output=section.refusal,
                    ),
                    lead=lead,
                )
            proof = coverage_check_command(tree, holder, title=coverage.title, body=section.body)
            # (command, is the proof): the flag travels beside the command it was
            # built with, never matched out of its text (`run_verify_command`).
            planned = [
                entry
                for entry in [(proof, True), *((command, False) for command in commands)]
                if entry[0]
            ]
            for index, (command, deterministic) in enumerate(planned, start=1):
                # Ours first, so the lease names the command even when it never
                # reports; a command that does (server-tests.sh) overwrites it.
                _announce(progress, f"{command} ({index}/{len(planned)})")
                if not tree.is_dir():
                    # `_announce` above writes the holder, so the holder is
                    # there; the checkout under it is what a command runs in,
                    # and a command started in a directory that is gone reports
                    # a shell error that reads like a failing suite.
                    raise ScratchGone(holder)
                # The flag is passed only when it is SET, so the one command this
                # verifier built as deterministic is the only call that carries
                # it and every other caller keeps the signature it always had.
                # Not a compatibility shim: no verify command other than the
                # proof is exempt from the host-pressure reading, by design
                # ("Exempting any verify command other than the proof" is out of
                # scope), so "the flag travels with the proof" IS the contract.
                proof_flag = {"deterministic": True} if deterministic else {}
                outcome = run_verify_command(
                    command, tree, footprint=footprint, extra_env=extra_env, **proof_flag
                )
                said.append(outcome.output)
                if not outcome.ok:
                    return _refusal(outcome, lead=lead)
                ran = command
        return VerifyOutcome(
            ok=True,
            outcome=GateOutcome.PASSED,
            command=ran,
            exit_code=0,
            output="".join(said),
        )
    except (GateCapacityUnavailable, ScratchGone) as exc:
        # No agent can fix a busy machine or a scratch volume that lost this
        # verification's checkout, and a land nothing examined must not pass.
        # UNAVAILABLE, and refused.
        return _refusal(
            VerifyOutcome(ok=False, outcome=GateOutcome.UNAVAILABLE, detail=str(exc)), lead=lead
        )


def _coverage_body(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    coverage: _Coverage,
    *,
    tree: Path,
    base: str,
) -> CandidateSection:
    """The fix-coverage text this candidate proves, or why it could not be assembled."""
    if not coverage.widen:
        return CandidateSection(body=coverage.body)
    return candidate_fix_section(session, ticket, workspace, tree=tree, base_sha=base)


@contextmanager
def _holding(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    footprint: DockerFootprint,
    *,
    candidate: str,
    orchestration_run_id: str | None,
) -> Iterator[GateLease]:
    """Hold host capacity for the whole verification, and give it back.

    A land verification is a test suite on the orchestration thread, so it
    queues in the ledger every other suite on this machine queues in rather than
    piling onto them. Released in `finally`: a lease left held by a refusal
    starves the machine for its TTL, and a refused land is the case that repeats.
    """
    lease = acquire_gate_capacity(
        session,
        footprint,
        ticket=ticket,
        workspace=workspace,
        transition=f"{LAND_VERIFY_TRANSITION} {candidate[:12]}",
        ttl_seconds=_LEASE_TTL_SECONDS,
        orchestration_run_id=orchestration_run_id,
    )
    try:
        yield lease
    finally:
        lease.release(session)


def _driving_orchestration_id(session: Session, ticket: Ticket) -> str | None:
    """The running orchestration landing ``ticket``, or None for a land nobody drives.

    A land from `loregarden_land_ticket` or the CLI has no orchestration, so it
    has no lease to keep; the newest running one is the driver's own.
    """
    return session.exec(
        select(OrchestrationRun.id)
        .where(
            OrchestrationRun.ticket_id == ticket.id,
            OrchestrationRun.status == OrchestrationRunStatus.RUNNING,
        )
        .order_by(col(OrchestrationRun.created_at).desc())
    ).first()


@contextmanager
def _keeping_alive(session: Session, orchestration_run_id: str | None) -> Iterator[None]:
    """Renew the driving orchestration's lease for as long as verification runs.

    The verification is the whole of the terminal stage's wait — the line, then
    the suite — and neither is a stage boundary, where the lease is otherwise
    renewed. Past `ORCHESTRATION_LEASE` the sweep failed lg-code-knowledge-1055's
    run as abandoned while its tests were still running.
    """
    if orchestration_run_id is None:
        yield
        return
    bind = session.get_bind()
    with OrchestrationLeaseKeepAlive(lambda: Session(bind), orchestration_run_id):
        yield


@contextmanager
def _syncing_progress(session: Session, lease: GateLease, path: Path) -> Iterator[None]:
    """Copy the commands' progress file onto the lease while they run.

    No lease (capacity accounting off) is no row to copy onto, so nothing runs.
    Its own sessions on the verifying session's engine: the copy happens on
    another thread, and a session is not shared across threads.
    """
    if not lease.lease_id:
        yield
        return
    bind = session.get_bind()
    with ProgressSync(lambda: Session(bind), lease.lease_id, path, _report_progress_problem):
        yield


def _report_progress_problem(message: str) -> None:
    # A lease with stale progress still reads as held, with its elapsed time;
    # the verification itself is unaffected, so this is a warning, not a refusal.
    logger.warning("land verification: %s", message)


class ScratchGone(RuntimeError):
    """The verification's scratch holder was removed while it was still running.

    A verification cuts its checkout, then waits in the capacity line, sometimes
    for half an hour. Something deletes that holder during the wait (who, is
    `lg-carry-product-3512`'s first job), and the first thing to touch it
    afterwards used to be `_announce`, whose `FileNotFoundError` escaped
    `publish_tree` through `tree_publish_scheduler._publish_once`: nine cuts of
    `lg-carry-product-817` in a row ended with a traceback in the server log, no
    verdict and no publish card, and the next landing repeated it.

    Raised instead, and caught in `_verify_in`, so a vanished scratch is what it
    is: a verification that could not run, UNAVAILABLE, naming the path that
    went — a fact about this machine, never a claim about the merge.
    """

    def __init__(self, holder: Path) -> None:
        super().__init__(
            f"its scratch checkout {holder} was removed while the verification was running, "
            "so nothing examined the cut"
        )


def _announce(path: Path, step: str) -> None:
    """Write a progress report the way the commands do: whole file, by rename.

    Progress is bookkeeping on the lease, never the work: a write that fails for
    any reason of its own (a full volume, a permission) is logged and the
    verification goes on. The one exception is the holder itself being gone,
    which is not a bookkeeping failure but the end of the verification, and is
    raised as `ScratchGone` for `_verify_in` to turn into a verdict.
    """
    report = LeaseProgress(step=step)
    staging = path.with_suffix(".tmp")
    try:
        staging.write_text(report.model_dump_json(exclude_none=True), encoding="utf-8")
        staging.replace(path)
    except OSError as exc:
        if not path.parent.is_dir():
            raise ScratchGone(path.parent) from exc
        logger.warning(
            "land verification: could not record progress %r in %s (%s); the verification "
            "goes on, and its lease shows the step before this one",
            step,
            path,
            exc,
        )


def _land_base(repo_root: Path, candidate: str) -> str:
    """The target's tip: the candidate merge's first parent (`merge_tips` writes
    it `-p target -p source`). "" when git cannot say, and the commands then fall
    back to a base of their own choosing — broader, never narrower."""
    parent = run_git(
        ["rev-parse", "--verify", "--quiet", f"{candidate}^1"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if parent.returncode != 0:
        logger.warning(
            "land verification: could not read the first parent of %s in %s (%s); "
            "the commands will choose their own diff base",
            candidate,
            repo_root,
            (parent.stderr or "git gave no reason").strip(),
        )
        return ""
    return parent.stdout.strip()


def verdict_words(outcome: GateOutcome) -> str:
    """A refusal's verdict in the operator's words: "never ran" or "failed"."""
    return _UNAVAILABLE_VERDICT if outcome is GateOutcome.UNAVAILABLE else _FAILED_VERDICT


#: The verdict words for a refusal the fix-coverage proof decided. It is neither
#: "the tests failed" nor "the tests never ran": no suite ran, a record is wrong,
#: and the two route to different people.
_STALE_VERDICT = "a fix-coverage record is stale"


def _refusal(outcome: VerifyOutcome, *, lead: int) -> VerifyOutcome:
    """The refusal with the operator's words on it, sized to the block message.

    A fix-coverage refusal spends the budget on the three facts a person acts on
    — the ticket that owes the fix, the field and the unresolvable value — rather
    than on the command and the tail of its output. Before this, a landing
    refused by a stale record read "the tests failed / exited 1 · $ <180
    characters of python invocation>", which named nobody.
    """
    stale = stale_records(outcome.output) if outcome.deterministic and not outcome.ok else None
    if stale is not None and stale.records:
        return replace(
            outcome,
            ok=False,
            detail=_inline_block(
                lead=lead,
                verdict=_STALE_VERDICT,
                command="",
                exit_code=None,
                reason=blocking_issue_line(stale),
                output="",
            ),
        )
    verdict = verdict_words(outcome.outcome)
    return replace(
        outcome,
        ok=False,
        detail=_inline_block(
            lead=lead,
            verdict=verdict,
            command=outcome.command,
            exit_code=outcome.exit_code,
            reason=outcome.detail,
            output=outcome.output,
        ),
    )


def _inline_block(
    *,
    lead: int,
    verdict: str,
    command: str,
    exit_code: int | None,
    reason: str,
    output: str,
) -> str:
    """The refusal as it has to look to survive `BLOCKING_ISSUE_INLINE_LIMIT`.

    Past that limit `record_blocking_issue` replaces the WHOLE message with
    "Stage '…' hit a blocking issue — see the Timeline tab for details.", which
    names neither branch, nor target, nor a failing suite — in the one place
    `TicketAttention` looks. So this is built to the budget rather than written
    and hoped for: the verdict first, inside the teaser; then the command and
    its exit code, so whose problem it is needs nothing opened; then as much of
    the output's tail as is left, and nothing at all when nothing is left. The
    full output is the artifact, which is where the twenty lines an operator
    reads actually live.
    """
    budget = BLOCKING_ISSUE_INLINE_LIMIT - lead
    lines = [verdict[: max(0, min(len(verdict), _TEASER_CHARS - lead))]]
    spent = len(lines[0])

    def take(line: str) -> None:
        nonlocal spent
        room = budget - spent - 1
        if room <= 0 or not line:
            return
        lines.append(line[:room])
        spent += 1 + len(lines[-1])

    said = reason or (f"exited {exit_code}" if exit_code is not None else "")
    # One line, so the exit code is never the part that gets dropped: it is
    # shorter than the command and it is what says whose problem this is.
    take(f"{said} · $ {command}" if said and command else (said or f"$ {command}"))
    # Chosen from the END. Taking the last twenty and then filling the budget
    # from the front of THAT keeps the head of the tail, which on a real suite
    # is the middle of the run — neither what it was doing nor what failed.
    for line in _trailing(output, room=budget - spent):
        take(line)
    return "\n".join(lines)


def _trailing(output: str, *, room: int) -> list[str]:
    """The last of `output`'s lines that fit in `room`, in the order they ran."""
    kept: list[str] = []
    spent = 0
    for line in reversed(output.strip().splitlines()[-_INLINE_OUTPUT_LINES:]):
        stripped = line.strip()
        # A blank line inside the tail is skipped, not an end: pytest puts one
        # between its last test and its summary, and ending there spent the
        # excerpt on the blank and kept neither.
        if not stripped:
            continue
        left = room - spent - 1
        if left <= 0:
            break
        if len(stripped) > left:
            # Cut, never dropped. A pytest run's last line is routinely longer
            # than what is left of the budget, and dropping it left the whole
            # message with no output at all: five publishes of
            # integration/lg-carry-product-817 were refused reading only "the
            # tests failed / exited 2 · $ bash .lefthook/scripts/server-tests.sh",
            # naming no test (lg-carry-product-3328). Its head is kept, which is
            # where a pytest line says which file and which test.
            kept.append(stripped[:left])
            break
        kept.append(stripped)
        spent += 1 + len(stripped)
    kept.reverse()
    return kept
