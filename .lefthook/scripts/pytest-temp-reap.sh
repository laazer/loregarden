#!/usr/bin/env bash
# Reap pytest run-temp roots whose owner is gone.
#
# server-tests.sh gives pytest a private `--basetemp`, which means pytest never
# prunes it and the EXIT trap is the only thing that removes it. A trap does not
# run when the shell is SIGKILLed, when the machine reboots mid-run, or when a
# capacity holder is force-released — so a killed run leaves its whole tree
# behind. On this machine TMPDIR is a 14 GiB scratch volume, and one abandoned
# 6 GiB tree is enough to fail every later suite with ENOSPC inside
# `shutil.copy` of the seeded database, which reads as a flaky test and is not
# one. Observed twice before this reaper existed (lg-carry-product-3354).
#
# So: each run stamps its pid, and every later run removes the roots whose pid
# is no longer alive. A root with no stamp is one this reaper did not create;
# it is removed once it is older than the hard wall limit, by which time no
# hook run can still own it.
#
# Never fails its caller: a root we cannot remove costs disk, and a reaper that
# raises costs the push.

_scratch_reaper() {
  local scripts py
  scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  py="$scripts/scratch_reaper.py"
  if [ -f "$scripts/server_python.sh" ]; then
    bash "$scripts/server_python.sh" "$py" "$@"
    return $?
  fi
  python3 "$py" "$@"
}

# reap_pytest_temp_roots <temp-dir> — remove abandoned loregarden-pytest-* roots.
reap_pytest_temp_roots() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  local stale_after="${LOREGARDEN_PYTEST_TEMP_STALE_MINUTES:-30}"
  if ! [[ "$stale_after" =~ ^[0-9]+$ ]]; then
    echo "pre-push: WARNING: LOREGARDEN_PYTEST_TEMP_STALE_MINUTES must be a non-negative integer, got '$stale_after'; using 30" >&2
  fi
  [ -d "$tmp_root" ] || return 0
  _scratch_reaper pytest-roots "$tmp_root" ||
    echo "pre-push: WARNING: scratch reaper failed on pytest roots under $tmp_root" >&2
  return 0
}

# stamp_pytest_temp_root <root> — record this shell as the root's owner.
stamp_pytest_temp_root() {
  local root="$1"
  echo "$$" >"$root/owner.pid" 2>/dev/null ||
    echo "pre-push: WARNING: could not stamp $root; a later run reaps it on age instead" >&2
  return 0
}

# The private root above is not the only thing a loregarden run leaves on this
# volume, and it was not what filled it on 2026-12-15. A direct `uv run pytest`
# from an agent worktree gets pytest's DEFAULT basetemp — `pytest-of-<user>/
# pytest-<n>` — which pytest prunes only to its last three; three runs of this
# suite are 7.6 GiB, more than half the volume. Jest's transform cache under
# `jest_dx` had grown to another 4.1 GiB across 1,036 directories. Together they
# took the volume to 100% and the control plane's own SQLite reads failed with
# "database or disk is full" — the third time this block landed, so the reaper
# now covers every root on the volume rather than only the one we name.
#
# Both are safe to remove once nothing is writing them: a default basetemp
# belongs to a finished run (a live one holds pytest's own `.lock`, which names
# its pid), and a transform cache regenerates on the next jest run.

# reap_default_pytest_basetemps <temp-dir> — remove finished pytest-of-*/pytest-N roots.
reap_default_pytest_basetemps() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  [ -d "$tmp_root" ] || return 0
  _scratch_reaper default-basetemps "$tmp_root" ||
    echo "pre-push: WARNING: scratch reaper failed on pytest basetemps under $tmp_root" >&2
  return 0
}

# reap_jest_transform_caches <temp-dir> — drop stale jest transform caches.
reap_jest_transform_caches() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  [ -d "$tmp_root" ] || return 0
  _scratch_reaper jest-caches "$tmp_root" ||
    echo "pre-push: WARNING: scratch reaper failed on jest caches under $tmp_root" >&2
  return 0
}

# reap_scratch_temps <temp-dir> — every root on the volume a finished run left.
reap_scratch_temps() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  [ -d "$tmp_root" ] || return 0
  _scratch_reaper reap "$tmp_root" ||
    echo "pre-push: WARNING: scratch reaper failed under $tmp_root" >&2
  return 0
}
