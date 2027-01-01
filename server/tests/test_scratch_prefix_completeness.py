"""Scan production creators for scratch-temp prefixes the reaper must name.

Roots are `server/loregarden`, `.lefthook/scripts`, and `client/scripts`. Test
fixtures and a live TMPDIR walk are not the census. Implied pytest-of and
jest_* child globs are named even though Jest, not this tree, writes them.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

pytestmark = pytest.mark.registry

SCAN_ROOTS = (
    OWN_CHECKOUT_ROOT / "server" / "loregarden",
    OWN_CHECKOUT_ROOT / ".lefthook" / "scripts",
    OWN_CHECKOUT_ROOT / "client" / "scripts",
)
SKIP_DIR_NAMES = frozenset({".venv", "node_modules", "__pycache__", ".git"})
SOURCE_SUFFIXES = frozenset({".py", ".sh", ".cjs", ".js"})
CREATOR_MARKERS = (
    "mkdtemp",
    "TemporaryDirectory",
    "tmp_prefix",
    "mktemp",
    "gettempdir",
    "os.tmpdir",
    "enableCompileCache",
    "loregarden-push-locks",
    "loregarden-stage-report-stop-hook",
    "loregarden-native-git-",
    "lg-capacity-",
    "loregarden-ts-org-catalog-",
    # Callers name the holder; mkdtemp lives in temp_holders, so a file that
    # only calls throwaway_tree / held_holder is still a production creator.
    "throwaway_tree",
    "held_holder",
)

_PREFIX = re.compile(
    r"""(?:prefix|tmp_prefix)\s*=\s*(?:f)?["']([A-Za-z0-9_.-]+)(?:\{[^"']*)?["']"""
)
_CONST_PREFIX = re.compile(
    r"""(?:PREFIX|prefix)\s*=\s*["']((?:loregarden-|lg-|review-|py-|criterion-|stage-)[^"']+)["']"""
)
_MKTEMP_D = re.compile(r"""mktemp\s+-d\s+[^\n]*?/([A-Za-z0-9_.-]+)-XXXXXX""")
_MKDTEMPSYNC = re.compile(
    r"""mkdtempSync[\s\S]{0,160}?["']((?:loregarden-|lg-|review-|py-|criterion-|stage-)[A-Za-z0-9_.-]*)["']"""
)
# Matcher registry entries. Comments in pytest-temp-reap.sh are not reach.
_FAMILY_PREFIX = re.compile(r"""Family\(\s*["']([^"']+)["']""")

IMPLIED = frozenset(
    {
        "pytest-of-",
        "jest-transform-cache-",
        "haste-map-",
        "perf-cache-",
        "node-compile-cache",
    }
)
# HOLDER_PREFIX = "loregarden-" is a filter over every holder, not a family.
GENERIC_PREFIXES = frozenset({"loregarden", "loregarden-", "lg", "lg-"})
NEVER_DELETE = frozenset(
    {
        "loregarden-native-git-",
        "loregarden-stage-report-stop-hook",
        "loregarden-push-locks",
    }
)
FILE_FAMILIES = frozenset(
    {
        "haste-map-",
        "perf-cache-",
        "loregarden-ts-org-catalog-",
        "lg-capacity-",
    }
)
LITERAL_FAMILIES = (
    ("lg-capacity-", "lg-capacity-"),
    ("loregarden-ts-org-catalog-", "loregarden-ts-org-catalog-"),
    ("loregarden-push-locks", "loregarden-push-locks"),
    ("loregarden-stage-report-stop-hook", "loregarden-stage-report-stop-hook"),
    ("loregarden-native-git-", "loregarden-native-git-"),
    ("enableCompileCache", "node-compile-cache"),
)
REGISTRY_CANDIDATES = (
    OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "scratch_reaper.py",
    OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "scratch_temp_reaper.py",
    OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "scratch_temp_registry.py",
    OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services" / "scratch_reaper.py",
)

_SOURCES: list[tuple[Path, str]] | None = None


def _sources() -> list[tuple[Path, str]]:
    global _SOURCES
    if _SOURCES is not None:
        return _SOURCES
    found: list[tuple[Path, str]] = []
    for root in SCAN_ROOTS:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            if not path.is_file() or path.suffix not in SOURCE_SUFFIXES:
                continue
            text = path.read_text(encoding="utf-8")
            if any(marker in text for marker in CREATOR_MARKERS):
                found.append((path, text))
    _SOURCES = found
    return found


def _keep_prefix(raw: str) -> str | None:
    kept = raw.split("{", 1)[0]
    if kept in GENERIC_PREFIXES:
        return None
    if kept.startswith(("loregarden-", "lg-", "review-", "py-", "criterion-", "stage-")):
        return kept
    return None


def _prefixes_from_source(text: str) -> set[str]:
    names: set[str] = set()
    for pattern in (_PREFIX, _CONST_PREFIX, _MKDTEMPSYNC):
        for match in pattern.finditer(text):
            kept = _keep_prefix(match.group(1))
            if kept:
                names.add(kept)
    for match in _MKTEMP_D.finditer(text):
        names.add(match.group(1) + "-")
    for needle, family in LITERAL_FAMILIES:
        if needle in text:
            names.add(family)
    return names


def production_scratch_prefixes() -> set[str]:
    names = set(IMPLIED)
    for _path, text in _sources():
        names.update(_prefixes_from_source(text))
    return names


def reaper_registry_text() -> str:
    """The matcher module. Bash comments and the invariant are not the registry."""
    for path in REGISTRY_CANDIDATES:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError("scratch reaper registry is missing")


def registered_family_prefixes(registry: str) -> set[str]:
    """Prefixes named by Family(...) in ``registry``. Comments are not families."""
    return set(_FAMILY_PREFIX.findall(registry))


def unreachable_prefixes(prefixes: set[str], registry: str) -> list[str]:
    """Census prefixes the matcher registry cannot name.

    Reach is a Family(...) entry, the same names match_family walks. A prefix
    that remains only in a bash comment is unreachable.
    """
    registered = registered_family_prefixes(registry)
    missing = []
    for prefix in sorted(prefixes):
        if prefix not in registered and prefix.rstrip("-") not in registered:
            missing.append(prefix)
    return missing


_THROWAWAY_PREFIX = re.compile(
    r"""throwaway_tree\s*\([\s\S]*?prefix\s*=\s*["']([A-Za-z0-9_.-]+)["']"""
)


def throwaway_tree_prefixes() -> set[str]:
    """Named holder prefixes passed to throwaway_tree in the production scan roots."""
    names: set[str] = set()
    for root in SCAN_ROOTS:
        if not root.is_dir():
            continue
        for path in root.rglob("*.py"):
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8")
            if "throwaway_tree" not in text:
                continue
            for match in _THROWAWAY_PREFIX.finditer(text):
                kept = _keep_prefix(match.group(1))
                if kept:
                    names.add(kept)
    return names


def test_census_includes_every_throwaway_tree_prefix() -> None:
    """AC2. throwaway_tree names the holder; merge-checks and gate-dry-run never call mkdtemp here.

    BREAK: a census that only opens files containing mkdtemp/TemporaryDirectory
    misses those prefixes, so dropping them from the registry would not fail
    test_every_production_scratch_prefix_is_reaped.
    """
    named = throwaway_tree_prefixes()
    assert "loregarden-merge-checks-" in named
    assert "loregarden-gate-dry-run-" in named
    missing = sorted(named - production_scratch_prefixes())
    assert missing == [], "completeness census missed throwaway_tree prefix(es): " + ", ".join(
        missing
    )


def test_scanner_reads_production_roots_only() -> None:
    """BREAK: a census that walks tests or the live TMPDIR names blobert and fixtures."""
    paths = [path for path, _text in _sources()]
    assert paths, "production scan found no creator files"
    for path in paths:
        relative = path.relative_to(OWN_CHECKOUT_ROOT).as_posix()
        assert not relative.startswith("server/tests/")
        assert "/tests/" not in relative
    prefixes = production_scratch_prefixes()
    assert "haste-map-" in prefixes
    assert "perf-cache-" in prefixes
    assert "loregarden-land-verify-" in prefixes
    assert "criterion-jest-" in prefixes
    assert "loregarden-ts-org-catalog-" in prefixes
    assert "loregarden-" not in prefixes
    assert "blobert_" not in prefixes
    assert "playwright" not in "".join(prefixes)
    assert "v8-compile-cache" not in prefixes, (
        "v8-compile-cache is registered only if a production creator or this suite writes it"
    )


def test_dropping_a_prefix_from_the_reaper_module_fails_completeness() -> None:
    """AC2. Completeness asks whether the matcher registry can reach a prefix.

    BREAK: `reaper_registry_text` concatenates `pytest-temp-reap.sh`, whose
    comments still name `loregarden-pytest-` and `pytest-of-`. Dropping those
    families from `scratch_reaper.FAMILIES` then leaves
    `test_every_production_scratch_prefix_is_reaped` green.
    """
    prefixes = production_scratch_prefixes()
    reaper = (OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "scratch_reaper.py").read_text(
        encoding="utf-8"
    )
    extras = [
        (OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "pytest-temp-reap.sh").read_text(
            encoding="utf-8"
        ),
        (
            OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services" / "scratch_space_invariant.py"
        ).read_text(encoding="utf-8"),
    ]
    stuck = []
    for prefix in sorted(prefixes):
        dropped = reaper.replace(prefix, "DROPPED-PREFIX-")
        missing = unreachable_prefixes({prefix}, "\n".join([*extras, dropped]))
        if prefix not in missing:
            stuck.append(prefix)
    assert stuck == [], (
        "completeness still reaches prefix(es) after they leave scratch_reaper.py: "
        + ", ".join(stuck)
    )
