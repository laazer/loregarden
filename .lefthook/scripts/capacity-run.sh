#!/usr/bin/env bash
# Run a command while holding host capacity on the loregarden ledger:
#
#   capacity-run.sh <label> [capacity flags…] -- <command…>
#   capacity-run.sh "pre-push server-tests" --footprint heavy --workspace loregarden -- bash x.sh
#   capacity-run.sh "mutation sweep" --footprint heavy --class sweep -- python sweep.py
#
# --class sweep marks a timing or mutation sweep: at most one per repository
# holds at a time, and a second waits, naming the holder's label, branch and pid.
# Every worktree of a repository shares its one slot (the wrapper passes the git
# common directory as --repo). Pushes and landings are ordinary work and never
# wait on a sweep's slot.
#
#   capacity-run.sh "fix push" --footprint heavy --priority "unblocks the queue" -- git push
#
# --priority "<reason>" joins ahead of every normal waiter, behind earlier
# priority ones; it never preempts a holder, and the reason is on the board.
#
#   capacity-run.sh "pre-push py-tests" --workspace blobert --push-command py-tests -- task hooks:python
#
# --push-command reserves the footprint recorded for that workspace's pre-push
# command (services/push_footprint.py), read at push time; it is what
# install-workspace-hooks.sh wraps another workspace's pre-push commands in.
#
#   capacity-run.sh "full suite" --footprint heavy --expect 45m -- pytest
#
# --expect is how long the command should take once it starts. The board marks a
# job that runs longer, and stops nothing. Without it, the longest of the recent
# runs with the same label stands in.
#
# Every repo loregarden tracks pushes from the same machine. Without this, three
# pre-push suites start together, each sized to half the cores, and fail on time
# rather than behaviour. With it they queue: the command starts when its
# footprint fits, and LOREGARDEN_CAPACITY_WORKERS tells it how many workers the
# grant pays for.
#
# Waiting in line is not a failure — `loregarden capacity run` prints the line
# and waits for as long as it keeps moving, however long that is. Six heavy
# suites ahead is hours, and an orderly line is never a reason to fail a push.
# Two things are, and they end differently:
#
# The line stopped moving: for LOREGARDEN_CAPACITY_STALL_SECONDS (default 3600)
# nothing ahead has finished, and no holder ahead has been seen using CPU or
# reporting progress. A holder that is working keeps the line alive for the first
# 4 hours of its hold; one nothing measures (an older wrapper, the docker pool)
# does not. Usually it is a holder that hung. The CLI exits 75 having said who is
# holding, how many are ahead and the estimate. The ledger is fine, so this is not
# retried — retrying would only rejoin at the back:
#   - at a terminal, ask: [p] proceed without reserving, [r] queue again,
#     anything else stops;
#   - with no terminal (an agent), fail with exit 75.
#
# The ledger is unusable (database locked, the CLI broken, a footprint the
# machine can never fit) — any other exit before the command starts. Then:
#   - retry with exponential backoff (1s, 2s, 4s … capped at 60s);
#   - at a terminal, after LOREGARDEN_CAPACITY_RETRIES failures (default 6) or
#     the hard cap, ask: [p] proceed without reserving, [r] wait and retry,
#     anything else stops;
#   - with no terminal (an agent), keep retrying until
#     LOREGARDEN_CAPACITY_HARD_CAP_SECONDS (default 3600) have passed since the
#     first failure, then fail. Time spent queued before it does not count.
#
# LOREGARDEN_CAPACITY=off runs the command unreserved, and says so. It skips the
# reservation only — the command itself still runs.
#
# The CLI comes from the PRIMARY checkout, not this one: a branch that adds a
# migration is refused by its own CLI (the shared-database guard), which would
# make every such push fail here. A primary checkout that predates the command
# runs the command unreserved with a warning — retrying cannot fix an old build.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=hook-noninteractive.sh
source "$SCRIPT_DIR/hook-noninteractive.sh"

warn() { printf 'capacity-run: %s\n' "$*" >&2; }

if [ $# -lt 1 ]; then
  warn "usage: capacity-run.sh <label> [capacity flags…] -- <command…>"
  exit 2
fi
label="$1"
shift
cli_args=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do
  cli_args+=("$1")
  shift
done
[ "${1:-}" = "--" ] && shift
if [ $# -eq 0 ]; then
  warn "no command given after --"
  exit 2
fi

# --priority "<reason>" joins the line ahead of every normal waiter. Checked
# here, not only by the CLI: any CLI exit before the command starts reads as
# "the ledger is unusable" below and is retried for up to an hour.
priority_at=""
for ((i = 0; i < ${#cli_args[@]}; i++)); do
  if [ "${cli_args[$i]}" = "--priority" ]; then
    priority_at="$i"
    reason="${cli_args[$((i + 1))]:-}"
    if [ -z "${reason//[[:space:]]/}" ] || [ "${reason#--}" != "$reason" ]; then
      warn "--priority needs a reason: it is kept on the lease and shown on the board"
      exit 2
    fi
  fi
done

# A merge-queue staging push skips another workspace's pre-push command, as it
# skips loregarden's own suites: the command would test the checkout the push
# fired from, not the pushed commit, and CI tests exactly that commit before it
# lands. staged-push.sh checks the commit's shape; every other push runs.
push_command=""
for ((i = 0; i < ${#cli_args[@]}; i++)); do
  [ "${cli_args[$i]}" = "--push-command" ] && push_command="${cli_args[$((i + 1))]:-}"
done
if [ -n "$push_command" ] && [ -n "${LOREGARDEN_PUSH_STAGED:-}" ]; then
  if push_repo="$(git rev-parse --show-toplevel 2>/dev/null)" &&
    bash "$SCRIPT_DIR/staged-push.sh" "$push_command" "$push_repo"; then
    exit 0
  fi
fi

if [ "${LOREGARDEN_CAPACITY:-}" = "off" ]; then
  warn "LOREGARDEN_CAPACITY=off — running '$label' WITHOUT reserving capacity."
  exec "$@"
fi

# LOREGARDEN_CAPACITY_CLI names the CLI outright — a specific checkout's
# scripts/loregarden-cli.sh, or a stand-in under test.
cli="${LOREGARDEN_CAPACITY_CLI:-}"
if [ -z "$cli" ]; then
  ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
  # shellcheck source=../../scripts/lib/primary-checkout.sh
  source "$ROOT/scripts/lib/primary-checkout.sh"
  primary="$(resolve_primary_checkout)" || primary="$ROOT"
  cli="$primary/scripts/loregarden-cli.sh"
  if [ ! -f "$primary/server/loregarden/cli/capacity.py" ]; then
    warn "WARNING: $primary predates 'loregarden capacity'; running '$label' WITHOUT reserving."
    warn "Update that checkout to main to queue for capacity."
    exec "$@"
  fi
  if ! grep -q -- '--stall-timeout' "$primary/server/loregarden/cli/capacity.py"; then
    # Its --max-wait counts time spent in line: a push far enough back gives up
    # before its turn, and reports it as a ledger failure.
    warn "WARNING: $primary predates queue-stall timeouts; waiting in line counts against"
    warn "its --max-wait. Update that checkout to main."
    stall_flag="--max-wait"
  fi
  if [ -n "$priority_at" ] && ! grep -q -- '--priority' "$primary/server/loregarden/cli/capacity.py"; then
    # An old CLI would refuse the flag, and that refusal would be retried as a
    # broken ledger. Queue normally instead, and say the priority was dropped.
    warn "WARNING: $primary predates --priority; queueing '$label' in the normal line."
    warn "Update that checkout to main, or prioritize the waiting lease with"
    warn "loregarden_prioritize_capacity_lease once it is in line."
    cli_args=("${cli_args[@]:0:$priority_at}" "${cli_args[@]:$((priority_at + 2))}")
  fi
  if ! grep -q -- '--push-command' "$primary/server/loregarden/cli/capacity.py"; then
    # It would refuse the flag. Reserve the size a push with nothing recorded
    # reserves anyway (push_footprint.FALLBACK_FOOTPRINT), and say so.
    kept=()
    skip=""
    for arg in ${cli_args[@]+"${cli_args[@]}"}; do
      if [ -n "$skip" ]; then skip=""; continue; fi
      if [ "$arg" = "--push-command" ]; then
        skip=1
        dropped_push=1
        continue
      fi
      kept+=("$arg")
    done
    if [ -n "${dropped_push:-}" ]; then
      warn "WARNING: $primary predates --push-command; '$label' reserves heavy, not its"
      warn "recorded footprint. Update that checkout to main."
      cli_args=(${kept[@]+"${kept[@]}"} --footprint heavy)
    fi
  fi
  if ! grep -q -- '--run-timeout' "$primary/server/loregarden/cli/capacity.py"; then
    kept=()
    skip=""
    for arg in ${cli_args[@]+"${cli_args[@]}"}; do
      if [ -n "$skip" ]; then skip=""; continue; fi
      if [ "$arg" = "--run-timeout" ]; then
        skip=1
        dropped_timeout=1
        continue
      fi
      kept+=("$arg")
    done
    if [ -n "${dropped_timeout:-}" ]; then
      warn "WARNING: $primary predates --run-timeout; '$label' runs with no time limit."
      warn "Update that checkout to main."
      cli_args=(${kept[@]+"${kept[@]}"})
    fi
  fi
fi
stall_flag="${stall_flag:---stall-timeout}"

# A sweep's slot is one per repository, so it is keyed by the git common
# directory, which every worktree of the repository shares.
is_sweep=""
prev=""
for arg in ${cli_args[@]+"${cli_args[@]}"}; do
  if [ "$arg" = "--class=sweep" ] || { [ "$prev" = "--class" ] && [ "$arg" = "sweep" ]; }; then
    is_sweep=1
  fi
  prev="$arg"
done
if [ -n "$is_sweep" ]; then
  if [ -n "${primary:-}" ] && ! grep -q -- '"--class"' "$primary/server/loregarden/cli/capacity.py"; then
    warn "WARNING: $primary predates sweep classes; '$label' runs as ordinary work, and"
    warn "the one-sweep-per-repository limit is NOT enforced. Update that checkout to main."
    kept=()
    skip=""
    for arg in ${cli_args[@]+"${cli_args[@]}"}; do
      if [ -n "$skip" ]; then skip=""; continue; fi
      case "$arg" in
        --class=*) continue ;;
        --class) skip=1; continue ;;
      esac
      kept+=("$arg")
    done
    cli_args=(${kept[@]+"${kept[@]}"})
  else
    common_dir="$(git rev-parse --git-common-dir 2>/dev/null)" &&
      repo_key="$(cd "$common_dir" && pwd -P)" || {
      warn "--class sweep needs a git repository: its slot is one per repository."
      exit 2
    }
    cli_args+=(--repo "$repo_key")
  fi
fi

repo="$(basename "$(git rev-parse --show-toplevel 2>/dev/null || pwd)")"
branch="$(git branch --show-current 2>/dev/null || true)"
# Where it runs: the branch alone when the worktree is named after it (the
# usual case — "lg-x-e33a13@claude/lg-x-e33a13" said one thing twice), else
# worktree@branch. services/capacity/capacity_label.py reads both forms back.
if [ -z "$branch" ]; then
  place="$repo"
elif [ "${branch##*/}" = "$repo" ]; then
  place="$branch"
else
  place="$repo@$branch"
fi
full_label="$label · $place"

hard_cap="${LOREGARDEN_CAPACITY_HARD_CAP_SECONDS:-3600}"
stall="${LOREGARDEN_CAPACITY_STALL_SECONDS:-3600}"
quiet_retries="${LOREGARDEN_CAPACITY_RETRIES:-6}"
# `loregarden capacity run`'s code for "still queued, but the line stopped moving".
EXIT_QUEUE_STALLED=75
# Its code for "you asked wrong" (cli/errors.py): an unknown workspace, a flag
# it refuses. Retrying cannot fix the arguments, so it is not a ledger failure.
EXIT_USAGE=2
started_file="${TMPDIR:-/tmp}/lg-capacity-$$-started"
trap 'rm -f "$started_file"' EXIT

# A person is here only when they can both answer the prompt and read it. git and
# lefthook attach /dev/tty to a hook's stdin whenever the session has a controlling
# terminal — including an agent's `git push`, whose output goes to a pipe nobody is
# watching. Checking stdin alone made such a push block on an unanswerable prompt
# until it was killed: 13h on two pushes before anyone looked. stderr carries the
# prompt, so requiring it too is the same question as "can they see what I asked?".
at_terminal() { [ -t 0 ] && [ -t 2 ]; }

# When the current run of ledger failures began; empty while there is none.
failing_since=""
failures=0
delay=1
while :; do
  rm -f "$started_file"
  "$cli" capacity run --label "$full_label" ${cli_args[@]+"${cli_args[@]}"} \
    "$stall_flag" "$stall" --started-file "$started_file" -- "$@"
  rc=$?
  if [ -e "$started_file" ]; then
    exit "$rc" # the command ran; its status is ours
  fi

  if [ "$rc" -eq "$EXIT_QUEUE_STALLED" ]; then
    warn "'$label' was still queued when the line stopped moving: nothing ahead finished or"
    warn "was seen working for ${stall}s (position, estimate and holder above). The ledger is fine."
    if at_terminal; then
      printf 'capacity-run: [p] proceed without reserving  [r] queue again  [other] stop: ' >&2
      answer=""
      read -r answer || answer=""
      case "$answer" in
        p | P)
          warn "proceeding WITHOUT a capacity reservation."
          exec "$@"
          ;;
        r | R)
          failing_since=""
          failures=0
          delay=1
          continue
          ;;
      esac
      warn "stopped."
    else
      warn "Push again to rejoin the line, or free the holder named above."
    fi
    exit "$EXIT_QUEUE_STALLED"
  fi

  if [ "$rc" -eq "$EXIT_USAGE" ]; then
    warn "the capacity CLI refused its arguments for '$label' (the reason is above); not retrying."
    exit "$EXIT_USAGE"
  fi

  failures=$((failures + 1))
  [ -z "$failing_since" ] && failing_since=$SECONDS
  failing=$((SECONDS - failing_since))
  warn "could not reserve capacity for '$label' (attempt $failures, failing for ${failing}s, exit $rc)."

  if at_terminal && { [ "$failures" -ge "$quiet_retries" ] || [ "$failing" -ge "$hard_cap" ]; }; then
    printf 'capacity-run: [p] proceed without reserving  [r] wait and retry  [other] stop: ' >&2
    answer=""
    read -r answer || answer=""
    case "$answer" in
      p | P)
        warn "proceeding WITHOUT a capacity reservation."
        exec "$@"
        ;;
      r | R)
        failing_since=""
        failures=0
        delay=1
        continue
        ;;
      *)
        warn "stopped."
        exit 1
        ;;
    esac
  fi

  if ! at_terminal && [ "$failing" -ge "$hard_cap" ]; then
    warn "gave up after ${failing}s of ledger failures (LOREGARDEN_CAPACITY_HARD_CAP_SECONDS=$hard_cap)."
    warn "The ledger error is printed above. LOREGARDEN_CAPACITY=off runs without reserving."
    exit 1
  fi
  sleep "$delay"
  delay=$((delay * 2))
  [ "$delay" -gt 60 ] && delay=60
done
