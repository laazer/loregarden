#!/usr/bin/env bash
# loregarden launcher (managed): written by loregarden's workspace installers
# (scripts/workspace_launcher.py). Do not edit by hand; a reinstall overwrites it.
#
# Runs a loregarden script from wherever this machine keeps loregarden, so what
# this repository commits names no one's home directory:
#
#   bash .lefthook/scripts/loregarden.sh workspace-gates.sh <file>...
#   bash .lefthook/scripts/loregarden.sh capacity-run.sh <label> [flags] -- <command>
#   bash .lefthook/scripts/loregarden.sh loregarden-cli.sh <arguments>
#   bash .lefthook/scripts/loregarden.sh root     # print where loregarden is
#
# Looked for in this order; the first one set is the answer:
#   1. the LOREGARDEN_ROOT environment variable
#   2. git config loregarden.root   (loregarden's installers record it per clone)
#   3. a folder named loregarden beside this repository's primary checkout, so a
#      linked worktree finds the same one
#
# No loregarden on this machine: hooks say so and let the work through. The gates
# are skipped, and a capacity-run command runs without queueing. A location that
# is set but wrong, or a folder that is not a whole loregarden, is refused: that
# machine has loregarden, and its gates must not stop running unnoticed.
set -uo pipefail

EX_UNAVAILABLE=69
TOP="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

say() { printf 'loregarden: %s\n' "$*" >&2; }

how_to_point() {
  say "point this clone at loregarden:  git config loregarden.root /path/to/loregarden"
}

refuse() {
  say "$1"
  how_to_point
  exit "$EX_UNAVAILABLE"
}

name="${1:-}"
case "$name" in
  workspace-gates.sh | capacity-run.sh) script=".lefthook/scripts/$name" ;;
  loregarden-cli.sh) script="scripts/$name" ;;
  root) script="" ;;
  *)
    say "usage: loregarden.sh (workspace-gates.sh | capacity-run.sh | loregarden-cli.sh | root) [arguments]"
    exit 2
    ;;
esac
shift

# git runs from this repository's root: a hook's GIT_DIR can be relative to it.
root="${LOREGARDEN_ROOT:-}"
found_by="the LOREGARDEN_ROOT environment variable"
if [ -z "$root" ]; then
  root="$(git -C "$TOP" config --type=path --get loregarden.root)"
  rc=$?
  # 1 is "not set". Anything else is a config git could not read, and reading
  # that as "no loregarden here" would skip the gates.
  [ "$rc" -le 1 ] || refuse "git could not read loregarden.root (exit $rc)"
  found_by="git config loregarden.root"
fi
if [ -z "$root" ]; then
  common="$(git -C "$TOP" rev-parse --path-format=absolute --git-common-dir)" ||
    refuse "git could not find this repository's primary checkout from $TOP"
  root="$(dirname "$(dirname "$common")")/loregarden"
  found_by=""
fi

if [ -n "$found_by" ] || [ -e "$root" ]; then
  case "$root" in
    /*) ;;
    *) refuse "$found_by is '$root', which is not an absolute path" ;;
  esac
  # The dispatcher stands for the checkout: no other project has one.
  if [ ! -f "$root/.lefthook/scripts/workspace-gates.sh" ] || { [ -n "$script" ] && [ ! -f "$root/$script" ]; }; then
    refuse "$root${found_by:+ (from $found_by)} is not a loregarden checkout with ${script:-its scripts} in it"
  fi
  if [ "$name" = root ]; then
    printf '%s\n' "$root"
    exit 0
  fi
  exec bash "$root/$script" "$@"
fi

say "not installed on this machine (looked for $root)"
case "$name" in
  workspace-gates.sh)
    say "SKIPPED its organization, silent-failure and UX gates; this commit is unchecked by them"
    how_to_point
    exit 0
    ;;
  capacity-run.sh)
    while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done
    [ $# -gt 1 ] || { say "no command given after --"; exit 2; }
    shift
    say "running without the capacity queue or its time limit: $*"
    how_to_point
    exec "$@"
    ;;
  *)
    how_to_point
    exit "$EX_UNAVAILABLE"
    ;;
esac
