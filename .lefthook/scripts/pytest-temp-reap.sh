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

# reap_pytest_temp_roots <temp-dir> — remove abandoned loregarden-pytest-* roots.
reap_pytest_temp_roots() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  local stale_after="${LOREGARDEN_PYTEST_TEMP_STALE_MINUTES:-30}"
  local root owner reaped=0 bytes=0 size
  if ! [[ "$stale_after" =~ ^[0-9]+$ ]]; then
    echo "pre-push: WARNING: LOREGARDEN_PYTEST_TEMP_STALE_MINUTES must be a non-negative integer, got '$stale_after'; using 30" >&2
    stale_after=30
  fi
  [ -d "$tmp_root" ] || return 0
  for root in "$tmp_root"/loregarden-pytest-*; do
    [ -d "$root" ] || continue
    owner=""
    [ -f "$root/owner.pid" ] && owner="$(cat "$root/owner.pid" 2>/dev/null || true)"
    if [ -n "$owner" ]; then
      # A live owner is a run in progress: leave it alone.
      kill -0 "$owner" 2>/dev/null && continue
    elif [ -z "$(find "$root" -maxdepth 0 -mmin "+$stale_after" 2>/dev/null)" ]; then
      # Unstamped and recent: it may belong to a run that has not stamped yet.
      continue
    fi
    size="$(du -sk "$root" 2>/dev/null | cut -f1)"
    [ -n "$size" ] || size=0
    if rm -rf "$root" 2>/dev/null; then
      reaped=$((reaped + 1))
      bytes=$((bytes + size))
    else
      echo "pre-push: WARNING: could not remove abandoned pytest temp root $root" >&2
    fi
  done
  if [ "$reaped" -gt 0 ]; then
    echo "pre-push: reaped $reaped abandoned pytest temp root(s), $((bytes / 1024)) MiB, under $tmp_root"
  fi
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
  local stale_after="${LOREGARDEN_PYTEST_TEMP_STALE_MINUTES:-30}"
  local parent root owner reaped=0 bytes=0 size
  [[ "$stale_after" =~ ^[0-9]+$ ]] || stale_after=30
  [ -d "$tmp_root" ] || return 0
  for parent in "$tmp_root"/pytest-of-*; do
    [ -d "$parent" ] || continue
    for root in "$parent"/pytest-[0-9]*; do
      [ -d "$root" ] || continue
      # pytest writes its pid to `.lock` and removes it on exit, so a live pid
      # there is a run in progress whatever its age. The root's own mtime stops
      # moving once the workers start: a full suite past the limit lost its tree
      # to another checkout's push, 5,617 errors (2026-12-26). `pytest-current`
      # cannot stand in for this, since it names only the newest of several runs.
      owner=""
      [ -f "$root/.lock" ] && owner="$(cat "$root/.lock" 2>/dev/null || true)"
      [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null && continue
      # No lock yet, or its run is dead: recent may still be starting.
      [ -z "$(find "$root" -maxdepth 0 -mmin "+$stale_after" 2>/dev/null)" ] && continue
      size="$(du -sk "$root" 2>/dev/null | cut -f1)"
      [ -n "$size" ] || size=0
      if rm -rf "$root" 2>/dev/null; then
        reaped=$((reaped + 1))
        bytes=$((bytes + size))
      else
        echo "pre-push: WARNING: could not remove finished pytest basetemp $root" >&2
      fi
    done
  done
  if [ "$reaped" -gt 0 ]; then
    echo "pre-push: reaped $reaped finished pytest basetemp(s), $((bytes / 1024)) MiB, under $tmp_root"
  fi
  return 0
}

# reap_jest_transform_caches <temp-dir> — drop stale jest transform caches.
reap_jest_transform_caches() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  local stale_after="${LOREGARDEN_JEST_CACHE_STALE_MINUTES:-1440}"
  local cache reaped=0 bytes=0 size
  [[ "$stale_after" =~ ^[0-9]+$ ]] || stale_after=1440
  [ -d "$tmp_root/jest_dx" ] || return 0
  for cache in "$tmp_root"/jest_dx/jest-transform-cache-*; do
    [ -d "$cache" ] || continue
    [ -z "$(find "$cache" -maxdepth 0 -mmin "+$stale_after" 2>/dev/null)" ] && continue
    size="$(du -sk "$cache" 2>/dev/null | cut -f1)"
    [ -n "$size" ] || size=0
    if rm -rf "$cache" 2>/dev/null; then
      reaped=$((reaped + 1))
      bytes=$((bytes + size))
    else
      echo "pre-push: WARNING: could not remove stale jest transform cache $cache" >&2
    fi
  done
  if [ "$reaped" -gt 0 ]; then
    echo "pre-push: reaped $reaped stale jest transform cache(s), $((bytes / 1024)) MiB, under $tmp_root"
  fi
  return 0
}

# reap_scratch_temps <temp-dir> — every root on the volume a finished run left.
reap_scratch_temps() {
  local tmp_root="${1:-${TMPDIR:-/tmp}}"
  reap_pytest_temp_roots "$tmp_root"
  reap_default_pytest_basetemps "$tmp_root"
  reap_jest_transform_caches "$tmp_root"
  return 0
}
