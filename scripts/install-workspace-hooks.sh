#!/usr/bin/env bash
# Install loregarden's organization guardrails into a workspace's pre-commit hooks,
# and queue its pre-push commands for host capacity (scripts/workspace_prepush_wrap.py).
#
# The orchestration gates already run these against every workspace during a run
# (agent_context/orchestration/*.yaml). This covers the other half: commits a
# human makes by hand, which no gate ever sees.
#
# The installed entries *reference* loregarden's copy rather than copying the
# scripts in. A copy in each repo is a copy that drifts, and these rules are
# meant to be one thing. They reach it through a small launcher written into the
# repo (scripts/workspace_launcher.py), because the entries are committed and
# each person keeps loregarden somewhere else.
#
# Usage:
#   scripts/install-workspace-hooks.sh /path/to/workspace [...]
#   scripts/install-workspace-hooks.sh --all                        # every workspace in the database
#   scripts/install-workspace-hooks.sh --check [--all | /path/to/workspace ...]   # report only
#
# Idempotent: the block is delimited by markers and rewritten in place. It names
# one dispatcher (.lefthook/scripts/workspace-gates.sh), not the gates, so a gate
# added there needs no reinstall; this only has to run again when the block
# itself changes, or here when this machine's loregarden moves.

set -euo pipefail

# The interpreter for the Python halves. The server names its own
# (services/workspace_integration.py), so it is not re-resolved from PATH on
# every call — through a pyenv shim that costs seconds per call, not
# milliseconds. A shell run falls back to python3.
PYTHON="${LOREGARDEN_PYTHON:-python3}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOREGARDEN_ROOT="$ROOT"

# The install records loregarden's path in the workspace's git config, so it must
# name a checkout that outlives this run. A linked worktree does not: installing
# from one strands every workspace when the branch merges, and --check from one
# reports every correctly installed workspace as outdated. Record the primary
# checkout, as install-workspace-docs.sh does.
# shellcheck source=lib/primary-checkout.sh
source "$ROOT/scripts/lib/primary-checkout.sh"
if primary="$(resolve_primary_checkout)" && [ "$primary" != "$ROOT" ]; then
  echo "note: pointing the workspace at the primary checkout $primary, not this worktree" >&2
  LOREGARDEN_ROOT="$primary"
fi

check_only=0
all=0
targets=()
for arg in "$@"; do
  case "$arg" in
    --check) check_only=1 ;;
    --all) all=1 ;;
    *) targets+=("$arg") ;;
  esac
done

# Every workspace's slug, by root: a workspace's pre-push commands reserve
# capacity under its slug. Read for path targets too, which may be a throwaway
# worktree of a workspace (`task workspace:hooks:pr`), matched by its main root.
listing_err="$(mktemp)"
trap 'rm -f "$listing_err"' EXIT
if ! listing="$("$PYTHON" "$ROOT/scripts/list_workspace_roots.py" --loregarden-root "$LOREGARDEN_ROOT" 2>"$listing_err")"; then
  if [ "$all" -eq 1 ]; then
    cat "$listing_err" >&2
    exit 1
  fi
  # A path target still gets its pre-commit block; only the pre-push wrapping
  # needs the slug. A note, so a caller reading stderr for why an install was
  # refused (services/workspace_integration.py) passes over it.
  echo "note: could not read the workspace list ($(head -n1 "$listing_err")); pre-push commands are left unwrapped" >&2
  listing=""
fi

slug_for() {
  local common main
  common="$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || return 0
  main="$(cd "$(dirname "$common")" && pwd -P)"
  while IFS=$'\t' read -r slug root; do
    [ -n "$root" ] && [ "$(cd "$root" 2>/dev/null && pwd -P)" = "$main" ] && { echo "$slug"; return 0; }
  done <<<"$listing"
}

if [ "$all" -eq 1 ]; then
  [ ${#targets[@]} -eq 0 ] || { echo "--all takes no paths" >&2; exit 2; }
  while IFS=$'\t' read -r _slug root; do
    [ -n "$root" ] && targets+=("$root")
  done <<<"$listing"
  [ ${#targets[@]} -gt 0 ] || { echo "no workspaces besides loregarden itself" >&2; exit 0; }
fi

if [ ${#targets[@]} -eq 0 ]; then
  echo "usage: $0 [--check] (--all | <workspace-root> [...])" >&2
  exit 2
fi

# The primary checkout may be on a branch that predates the dispatcher (this
# script running from a worktree ahead of main). Writing a block that names a
# missing script would fail every commit in every workspace.
dispatcher="$LOREGARDEN_ROOT/.lefthook/scripts/workspace-gates.sh"
if [ "$check_only" -eq 0 ] && [ ! -f "$dispatcher" ]; then
  echo "refusing: $dispatcher does not exist — merge the branch that adds it, then run this from $LOREGARDEN_ROOT" >&2
  exit 1
fi

status=0
for target in "${targets[@]}"; do
  if [ ! -e "$target/.git" ]; then  # a file, not a directory, in a linked worktree
    echo "skip: $target is not a git repository" >&2
    status=1
    continue
  fi
  if [ ! -f "$target/lefthook.yml" ]; then
    echo "skip: $target has no lefthook.yml (install lefthook there first)" >&2
    status=1
    continue
  fi
  if ! "$PYTHON" "$ROOT/scripts/install_workspace_hooks.py" \
    --config "$target/lefthook.yml" \
    --loregarden-root "$LOREGARDEN_ROOT" \
    --slug "$(slug_for "$target")" \
    ${check_only:+$([ "$check_only" -eq 1 ] && echo --check)}; then
    status=1
  fi
done

exit "$status"
