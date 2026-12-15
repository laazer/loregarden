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
