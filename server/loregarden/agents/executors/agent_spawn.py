"""Start a detached agent, on either transport, through one wrapper.

Lifted out of `print_mode` so that module keeps only the budget loop and the
result shaping. The two transports differ in exactly one thing — who the
wrapper's parent is — and they run the *identical* `sh -c` wrapper, which is
what keeps the tailing loop, the settlement path and the stop path
transport-blind. A tmux branch anywhere downstream would give the stop path a
second way to be wrong.

Survival is `start_new_session=True` plus the wrapper's own output files, both
of which the FILE transport has. tmux buys one thing neither does: an operator
can `tmux attach` to a live agent and watch it. It is also strictly *less*
reliable — its server can die independently of both the agent and loregarden,
and the honest consequence of that is a run with no `.rc`, settled FAILED
rather than assumed complete.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from loregarden.agents.cli_invocation import invocation_env
from loregarden.db import session as db_session_module
from loregarden.models.domain import AgentRun, AgentTransport
from loregarden.services.runs.run_output_files import (
    RunOutputPaths,
    ensure_dir,
    paths_for,
    run_file_stem,
    tmux_argv,
    tmux_session_name,
    wrap_for_files,
    write_env_file,
    write_prompt_file,
)
from sqlmodel import Session

logger = logging.getLogger(__name__)


class AgentSpawnError(subprocess.SubprocessError):
    """The agent's process could not be started detached; no agent ran.

    The executor settles the run FAILED with this text the moment it is raised
    (`cli.CliAgentExecutor.execute`). Before this type, a tmux refusal was a bare
    `CalledProcessError` the executor did not catch: it escaped to the
    orchestration's run boundary, the run stayed in flight, and the orphan sweep
    failed it a moment later as "left in flight" — the only failure the run
    ever carried (blob-sprite-studio-224, run_1f828e and run_54ab16).
    """


class TmuxSpawnError(subprocess.CalledProcessError, AgentSpawnError):
    """`tmux new-session` failed, with tmux's own words in the message.

    A plain `CalledProcessError` drops `stderr` from `str()`, so the run's
    failure read "returned non-zero exit status 1" and nothing else — the reason
    (`server exited unexpectedly`, `duplicate session`, an unknown option on an
    old tmux) was captured and then thrown away. Still a `CalledProcessError`,
    so nothing that catches one changes.

    The message leads with what tmux said and does not repeat the argv. The argv
    holds the whole pane command — over 16 000 characters when tmux refuses it
    as too long — so `CalledProcessError`'s own `Command '[…]' returned …` put
    the reason past every width it was stored in, and the orchestration's error
    read `Command …[cut]`. `cmd` still carries the argv for a caller that wants it.
    """

    def __str__(self) -> str:
        said = (self.stderr or "").strip() or "<tmux printed nothing on stderr>"
        return (
            f"tmux said: {said} (tmux new-session exited {self.returncode}; "
            f"launch command of {len(shlex.join(self.cmd))} characters)"
        )


@dataclass(frozen=True)
class SpawnedAgent:
    """What the caller needs to supervise and to stop a detached agent.

    `pid` is the wrapper's, which is the session leader and the ancestor a
    `killpg` reaches the agent through. `handle` is None on tmux: tmux owns the
    process, so there is no `Popen` to hold and no child to reap.

    `pid` is None only on tmux, and only for an agent that exited before tmux
    could name its pane — see `_spawn_in_tmux`. The run then has no process to
    signal or to record an identity for, and `session` is what answers whether
    it is still running: tmux destroys a session with its last pane, so the
    session outliving the pid question means the agent is still working.
    """

    pid: int | None
    transport_used: AgentTransport
    paths: RunOutputPaths
    handle: subprocess.Popen | None
    session: str | None = None


def resolve_transport(pinned: AgentTransport | None) -> AgentTransport:
    """Which transport to use. `pinned` wins; None means auto-detect.

    A pinned FILE is never quietly upgraded because tmux happens to exist on the
    host — that setting is how an operator turns the less reliable transport off.
    """
    if pinned is not None:
        return pinned
    return AgentTransport.TMUX if shutil.which("tmux") else AgentTransport.FILE


def transport_line(transport: AgentTransport, stem: str) -> str:
    """The SYS line announcing how this run was spawned, in the house style.

    A line rather than a field somewhere: it sits in the feed at the point the
    spawn happened, next to the reattach markers, so a run that survived two
    restarts reads as a sequence rather than as one overwritten fact.
    """
    if transport is AgentTransport.TMUX:
        return f"transport · tmux (session {tmux_session_name(stem)})"
    return f"transport · {transport.value}"


def record_agent_transport(run_id: str, transport: AgentTransport) -> None:
    """Store how this run was detached, in its own short-lived session.

    Written at the same point the pid is recorded, and for the same reason: the
    session driving the run may sit in a transaction old enough that a reader on
    another connection — which is exactly who reattaches — would not see it.
    """
    try:
        with Session(db_session_module.engine) as session:
            run = session.get(AgentRun, run_id)
            if run is None:
                return
            run.agent_transport = transport
            session.add(run)
            session.commit()
    except Exception:  # noqa: BLE001 — never fail a run over its own bookkeeping
        logger.warning("Could not record the transport for run %s", run_id, exc_info=True)


def spawn_agent(
    invocation,
    repo_root: Path,
    *,
    run_id: str,
    run_code: str,
    transport: AgentTransport,
) -> SpawnedAgent:
    """Start `invocation` detached, writing into this run's own three files."""
    ensure_dir()
    paths = paths_for(run_code, run_id)
    # Written before the spawn, on both transports: the wrapper redirects its
    # stdin from this file, so it has to exist by the time `sh` runs. A tmux
    # pane has no stdin but it does have a filesystem, which is the whole
    # reason the prompt travels as a file rather than through a pipe.
    prompt = invocation.stdin_prompt
    if prompt:
        write_prompt_file(paths, prompt)
    cwd = invocation.cwd or str(repo_root)
    wrapped = wrap_for_files(invocation.argv, paths, stdin_from_prompt=bool(prompt), cwd=cwd)
    env = invocation_env(invocation)
    if transport is AgentTransport.TMUX:
        # Only this transport needs the environment on disk: `Popen(env=...)`
        # hands it to the child directly, and a FILE-transport run should not
        # leave its credentials in a file nothing reads.
        write_env_file(paths, env)
        stem = run_file_stem(run_code, run_id)
        pid = _spawn_in_tmux(wrapped, cwd=cwd, env=env, paths=paths, stem=stem)
        return SpawnedAgent(
            pid=pid,
            transport_used=transport,
            paths=paths,
            handle=None,
            session=tmux_session_name(stem),
        )
    proc = _spawn_detached(wrapped, cwd=cwd, env=env)
    return SpawnedAgent(pid=proc.pid, transport_used=transport, paths=paths, handle=proc)


def _spawn_detached(wrapped: list[str], *, cwd: str, env: dict[str, str]) -> subprocess.Popen:
    """The dependency-free transport: the wrapper as a session leader of its own.

    `start_new_session` is what detaches it. Without it the agent is in this
    process's group, so a Ctrl-C, a reload, or anything else that signals the
    group takes a turn that may be minutes in — and backend edits *require* a
    reload to be picked up, so that happens by design rather than by accident.

    All three standard streams are DEVNULL here. A pipe makes the server the
    reader or the writer, so when the server goes the pipe has no counterpart
    and everything the agent says — or everything it was still waiting to be
    told — is lost; that is the defect this ticket removes. The wrapper's own
    redirects supply stdout, stderr and the prompt.
    """
    return subprocess.Popen(
        wrapped,
        cwd=cwd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        bufsize=0,
        start_new_session=True,
    )


#: Where `env` and `sh` live on both supported hosts. Spelled absolutely on
#: purpose: the pane command is resolved by the tmux SERVER's PATH, and the
#: server's environment is the thing this prefix exists to stop mattering.
_ENV_BIN = "/usr/bin/env"
_SH_BIN = "/bin/sh"
#: The config file loregarden's tmux server starts from: none. See `_spawn_in_tmux`.
_NO_TMUX_CONFIG = "/dev/null"

#: How long a pane tmux has named gets to become its own session leader. The
#: transition is the child's first syscall after `fork()`, so it normally takes
#: microseconds; the budget is for a host so loaded the child is not scheduled.
_PANE_SETSID_SECONDS = 10.0
_PANE_SETSID_POLL_SECONDS = 0.001


def _under_env(paths: RunOutputPaths, wrapped: list[str]) -> list[str]:
    """`wrapped`, prefixed so the pane runs under exactly this run's environment.

    `subprocess.run(..., env=env)` hands the environment to the tmux CLIENT. The
    pane is forked by the tmux SERVER, whose environment was frozen by whichever
    `new-session` started it — so the FIRST spawn on a host works and every
    later one inherits the first one's environment for as long as that server
    lives. For a parallel stage that means lanes two and three run under lane
    one's run identity, MCP config, model and effort, and every MCP write they
    make claims lane one. It does not present as a crash: an expired OAuth token
    exits 0, so the lane reads as an empty SUCCEEDED run.

    `env -i` rather than tmux's own `-e K=V`: `invocation_env` STRIPS
    `RUN_IDENTITY_ENV_VARS` and `STATE_BINDING_ENV_VARS` out of the supervising
    process's environment precisely so a run's identity can only come from the
    invocation's overlay, and `-e` can only *add* — a stripped variable the
    server happens to carry would survive it. `-i` makes the pane's environment
    exactly the one computed here. It also has no tmux version floor, where `-e`
    needs 3.2.

    The values are SOURCED from `paths.env` rather than spelled in this list,
    because this list is argv: a pane command is readable by `ps` for the length
    of the client call and by `tmux list-panes -F '#{pane_start_command}'` for
    the session's whole life, and it carries the host's API tokens. `set -a`
    exports what the file defines and `exec "$@"` replaces the sourcing shell
    with the wrapper — so the pane process is still the wrapper, still the
    session leader whose group a `killpg` reaches the agent through.

    The pane removes the file itself, between sourcing it and `exec`. Nothing
    reads it after that point, and deleting it here rather than at settlement
    is what keeps the window it exists in a few milliseconds wide instead of the
    run's whole lifetime — the environment holds credentials, and the settlement
    sweep still covers the case where the pane died before it got this far. Not
    `&&`: a delete that fails must not stop the agent from starting.
    """
    quoted = shlex.quote(str(paths.env))
    source = f'set -a; . {quoted}; set +a; rm -f {quoted}; exec "$@"'
    return [_ENV_BIN, "-i", _SH_BIN, "-c", source, _SH_BIN, *wrapped]


def _spawn_in_tmux(
    wrapped: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    paths: RunOutputPaths,
    stem: str,
) -> int | None:
    """Run the wrapper as a detached tmux pane, and report the pane's pid.

    The pane process IS the wrapper, so the recorded pid is the same kind of pid
    the FILE transport records: a session leader whose group a `killpg` reaches
    the agent through. A tmux that cannot start the session raises rather than
    falling back — reporting FILE for a run nobody can attach to would be the
    column asserting something untrue.

    The pid comes back from `new-session` itself (`-P -F`) rather than from a
    second `display-message` call. A pane that has already exited takes its
    session with it, so the second call raced the agent: it exited 1 — or
    printed nothing, which `int()` turned into a `ValueError` — and an agent
    that had already done its work and recorded its exit code died as an
    exception with no status instead. The short-lived agents are the ones that
    fail fast (a bad argv, an expired token), which is exactly when the status
    matters.

    None therefore means "the pane is already gone", not "the spawn failed":
    the wrapper wrote `.rc` before it exited, and that is what settles the run.

    The server is loregarden's own (`tmux_argv`), and `exit-empty off` is set in
    the SAME client call that creates the session, ahead of it. With tmux's
    default `exit-empty on` the server exits when its last session ends, so a
    sibling lane's agent finishing at the moment this client connected killed
    the server under it: `server exited unexpectedly`, exit 1, and a parallel
    lane that failed to spawn for no reason of its own (7/200 in an isolated
    repro). A server that never exits on empty cannot race that way, and setting
    it in the call itself covers a server some other client started first.
    `new-session` stays the LAST command in the list: tmux splits its argv on a
    bare `;`, and the pane command is the tail.

    `-f /dev/null` because this server forks agents, not the operator's shells:
    a `destroy-unattached on` or `remain-on-exit on` in `~/.tmux.conf` would
    destroy a detached session at once, or keep a finished one alive and read as
    a working agent. `-f` applies only to the client that starts the server.

    The pane command sources its own environment (`_under_env`) because `env=`
    below reaches only the tmux client. `cwd` needs the same treatment, and the
    wrapper does it (`wrap_for_files(cwd=...)`): the client's directory reaches
    the pane only while the directory the server started in still exists.
    """
    session = tmux_session_name(stem)
    argv = [
        *tmux_argv("-f", _NO_TMUX_CONFIG),
        "set-option",
        "-g",
        "exit-empty",
        "off",
        ";",
        "new-session",
        "-d",
        "-P",
        "-F",
        "#{pane_pid}",
        "-s",
        session,
        *_under_env(paths, wrapped),
    ]
    created = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if created.returncode != 0:
        raise TmuxSpawnError(created.returncode, argv, created.stdout, created.stderr)
    reported = created.stdout.strip()
    if reported.isdigit():
        return _await_session_leader(int(reported), session)
    logger.warning(
        "tmux started session %s but reported no pane pid (%r); the agent exited before "
        "tmux could name it, so this run is supervised and settled from its .rc file "
        "rather than from a pid",
        session,
        reported,
    )
    return None


def _await_session_leader(pid: int, session: str) -> int:
    """Return `pid` once it leads its own process group, as `SpawnedAgent` promises.

    `new-session -P` prints the pane pid from the tmux server straight after
    `fork()`, while the child's `forkpty` has not necessarily reached its
    `setsid()`. Until it does, the pane is still in the tmux *server's* group,
    so `os.getpgid(pid)` names the server, and a stop in that window would
    either be refused as "not ours" or — through `getpgid` — signal the server
    and every agent's pane with it. `Popen(start_new_session=True)` closes the
    same window for the FILE transport by not returning until the child has
    exec'd; this does the same for tmux, so the pid is a session leader on both
    transports by the time anyone holds it.

    A pane that is already gone is returned as is: it exited after `setsid()`
    (it ran the wrapper, which is the only thing that exits on its own), and the
    run settles from its `.rc`.
    """
    deadline = time.monotonic() + _PANE_SETSID_SECONDS
    while True:
        try:
            if os.getpgid(pid) == pid:
                return pid
        except ProcessLookupError:
            return pid  # silent-ok: the pane already exited; its .rc settles the run
        if time.monotonic() >= deadline:
            break
        time.sleep(_PANE_SETSID_POLL_SECONDS)
    killed = subprocess.run(
        tmux_argv("kill-session", "-t", session), capture_output=True, text=True, check=False
    )
    if killed.returncode != 0:
        logger.warning(
            "Could not kill tmux session %s after its pane never led a group: %s",
            session,
            killed.stderr.strip(),
        )
    raise AgentSpawnError(
        f"tmux pane {pid} of session {session} did not become a session leader within "
        f"{_PANE_SETSID_SECONDS:.0f}s; the session was killed rather than left running "
        "with a pid no stop could reach"
    )


def tmux_session_gone(session: str) -> bool:
    """Whether `session` no longer exists — tmux's answer to "is it finished?".

    tmux destroys a session with its last pane, so the session's existence is
    the liveness of the pane process. This is the only liveness test available
    for a pane tmux never named a pid for, and it is the *safe* direction of
    that gap: settling a run whose agent is still appending to `.out` would have
    the orchestrator commit the working tree out from under it.

    A tmux that cannot be asked at all — its server died, which it may do
    independently of both the agent and loregarden — reads as gone, which is
    the same answer a dead pane gives and settles the run from whatever `.rc`
    holds. There is no third outcome to report: with no pid and no tmux there is
    nothing left to watch the run with.
    """
    asked = subprocess.run(
        tmux_argv("has-session", "-t", session),
        capture_output=True,
        text=True,
        check=False,
    )
    if asked.returncode != 0:
        logger.info("tmux reports session %s gone: %s", session, asked.stderr.strip())
    return asked.returncode != 0
