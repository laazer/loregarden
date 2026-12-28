#!/usr/bin/env bash
# lefthook `skip` condition for the pre-push test suites: exits 0 — skip the
# suite — only for a merge-queue staging push, and 1 for every other push.
#
#   bash .lefthook/scripts/staged-push.sh <suite name> [<repository>]
#
# <repository> is the checkout the push fired from; it defaults to the one this
# script lives in. capacity-run.sh passes another workspace's root when it wraps
# that workspace's pre-push command (--push-command), so a staging push there
# skips the same way without the workspace carrying a copy of this script.
#
# A staging push is one commit cut directly on the remote base's tip
# (`git_merge_noco.squash_onto`), pushed as `publish/<branch>` by the control
# plane (`git_automation.push_commit_as`), which names the commit in
# LOREGARDEN_PUSH_STAGED. The suites would test the wrong tree for it: they run
# in the checkout the push fired from — the primary checkout, on whatever it
# holds — not on the pushed commit. And the commit cannot reach the base without
# its pull request's required checks passing on exactly that commit: the merge
# queue (lg-milestone-that-967) refuses to land a tree other than the one that
# went green. So the run here proves nothing about the work and costs a heavy
# capacity lease for up to 37 minutes; CI on the staged commit is the one test
# of the merged tree. It runs as a `skip` condition, before `capacity-run.sh`,
# so a staging push does not wait in line for capacity it will not use.
#
# Checked, not a flag anyone can set: the named commit must exist, be new to the
# remote base, and have one parent, a commit the base's first-parent line stood
# at — the shape every staging cut has and an ordinary branch push does not. The
# signed-commits gate still runs.
#
# The parent is on the base's line, not necessarily its tip: the push checkout
# shares refs with the primary checkout, so any fetch between the cut and the
# push moves origin/<base>. A tree's publish runs ~30 minutes of land
# verification between the two, and on 2026-12-17 main took #1476 and #1481 in
# that window; the old tip-equality check refused, the suites ran in the push
# checkout (which never has client/node_modules) and failed the publish. A cut
# behind the tip is still safe to skip: the merge queue re-stages any entry
# whose base moved after its cut (merge_queue_loop.py, staged_base_sha), so
# nothing lands that CI did not test on the tip it lands on.
set -uo pipefail

suite="${1:-pre-push suite}"
sha="${LOREGARDEN_PUSH_STAGED:-}"
base="${LOREGARDEN_PUSH_STAGED_BASE:-main}"
[ -n "$sha" ] || exit 1

root="${2:-$(cd "$(dirname "$0")/../.." && pwd)}"
if ! parents="$(git -C "$root" rev-list --parents -n 1 "$sha" 2>/dev/null)"; then
  echo "pre-push: LOREGARDEN_PUSH_STAGED names $sha, not a commit here; running $suite" >&2
  exit 1
fi
tip="$(git -C "$root" rev-parse --verify --quiet "refs/remotes/origin/$base" || true)"
read -r -a ids <<< "$parents"
if [ -z "$tip" ]; then
  echo "pre-push: refs/remotes/origin/$base is not fetched here, so $sha cannot be checked; running $suite" >&2
  exit 1
fi
if [ "${#ids[@]}" -ne 2 ]; then
  echo "pre-push: $sha has $((${#ids[@]} - 1)) parents, not one commit cut on origin/$base; running $suite" >&2
  exit 1
fi
if git -C "$root" merge-base --is-ancestor "$sha" "$tip" 2>/dev/null; then
  echo "pre-push: $sha is already on origin/$base, not a new cut; running $suite" >&2
  exit 1
fi
cut_on="${ids[1]}"
# grep reads to the end (no -q): stopping early would SIGPIPE rev-list, and
# pipefail would read that as "not on the line".
if ! git -C "$root" rev-list --first-parent "$tip" | grep -Fx "$cut_on" >/dev/null; then
  echo "pre-push: $sha is cut on ${cut_on:0:12}, which origin/$base's first-parent line never stood at; running $suite" >&2
  exit 1
fi
echo "pre-push: $suite skipped: merge-queue staging push of ${sha:0:12}, cut on origin/$base at ${cut_on:0:12}."
if [ "$cut_on" != "$tip" ]; then
  echo "pre-push: origin/$base has moved to ${tip:0:12} since the cut; the merge queue re-stages it on the tip before it lands."
fi
echo "pre-push: its pull request's required CI tests exactly this commit before it can land."
exit 0
