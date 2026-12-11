"""`{{lg:threshold:KEY}}`, resolved at render — before the cap (AC1, AC12 clause i).

The documents the control plane renders into a prompt carry a placeholder, not a
number. Two things can go wrong quietly, and both are what this module is shaped
around:

- **Resolving after the cap** cuts a placeholder in half, so the agent reads
  `{{lg:thresh` and nothing says so. Resolution happens at the choke point,
  before any cap is measured or applied, and the truncation notice counts the
  text the agent actually received.
- **An unresolved placeholder emitted raw or deleted.** Raw braces are the one
  thing AC12 clause (i) forbids outright, and deleting it leaves "The cap is
  chars", which still reads as finished prose. So an unresolvable placeholder
  renders as `[unresolved threshold KEY]` and is collected for the caller to
  report, the way `PromptTruncation` already is.

One pass, never recursive: a resolved value is not re-expanded, so nothing a row
holds can make the renderer loop.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain.threshold_enums import ResolutionOutcome
from loregarden.services.thresholds.registry import THRESHOLDS, threshold_by_key
from loregarden.services.thresholds.render import default_repo_root
from loregarden.services.thresholds.resolve import resolve_row

logger = logging.getLogger(__name__)

#: What a placeholder starts with. Nothing may leave a render path carrying it.
PLACEHOLDER_PREFIX = "{{lg:threshold:"

_PLACEHOLDER_RE = re.compile(r"\{\{lg:threshold:(?P<key>[^}]*)\}\}")


def unresolved_marker(key: str) -> str:
    """What an unresolvable placeholder renders as: visible, and not a number."""
    return f"[unresolved threshold {key}]"


@dataclass(frozen=True)
class UnresolvedThreshold:
    """A placeholder that reached a prompt without a value, and why."""

    key: str
    reason: str

    def describe(self) -> str:
        return f"{self.key or '(no key)'}: {self.reason}"


def resolve_placeholders(
    text: str, *, repo_root: Path | None = None, thresholds=THRESHOLDS
) -> tuple[str, list[UnresolvedThreshold]]:
    """`text` with every threshold placeholder resolved, and the ones that were not.

    `repo_root` defaults to the checkout this code was loaded from: the
    registry's locators are paths in loregarden's tree, not in whichever
    workspace a run happens to be against.
    """
    if PLACEHOLDER_PREFIX not in text:
        return text, []
    root = Path(repo_root) if repo_root is not None else default_repo_root()
    by_key = {spec.key: spec for spec in thresholds}
    unresolved: list[UnresolvedThreshold] = []

    def substitute(match: re.Match[str]) -> str:
        key = match.group("key").strip()
        spec = by_key.get(key) if thresholds is not THRESHOLDS else threshold_by_key(key)
        if spec is None:
            unresolved.append(
                UnresolvedThreshold(key=key, reason="no row in services/thresholds/registry.py")
            )
            return unresolved_marker(key)
        resolved = resolve_row(root, spec)
        if resolved.outcome is ResolutionOutcome.UNENFORCED:
            # The row IS the only place this number is written down, which is
            # what `UNENFORCED` records. Rendering its quoted form keeps the
            # single source single.
            return spec.value_display
        if resolved.outcome is ResolutionOutcome.RESOLVED and resolved.value_in_unit is not None:
            return str(resolved.value_in_unit)
        unresolved.append(UnresolvedThreshold(key=key, reason=resolved.reason or "did not resolve"))
        return unresolved_marker(key)

    rendered = _PLACEHOLDER_RE.sub(substitute, text)
    if unresolved:
        logger.warning(
            "Unresolved threshold placeholder(s) in a rendered block: %s",
            "; ".join(item.describe() for item in unresolved),
        )
    return rendered, unresolved


def resolve_into(
    text: str, collector: list[UnresolvedThreshold] | None, *, repo_root: Path | None = None
) -> str:
    """`resolve_placeholders` for a caller that only wants the text.

    The collector is the same shape as the truncation collector: without it the
    caller has no way to report, which is how a contract vanished from a prompt
    in silence once already.
    """
    rendered, unresolved = resolve_placeholders(text, repo_root=repo_root)
    if collector is not None:
        collector.extend(unresolved)
    return rendered


__all__ = [
    "PLACEHOLDER_PREFIX",
    "UnresolvedThreshold",
    "resolve_into",
    "resolve_placeholders",
    "unresolved_marker",
]
