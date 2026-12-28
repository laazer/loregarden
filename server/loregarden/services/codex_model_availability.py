"""A Codex model pin is saved only if the signed-in Codex account can run it.

blobert's workspace pinned ``gpt-5.5``. Codex stopped serving it to ChatGPT
accounts, and every Codex stage on blob-sprite-studio-191 then failed with
"The 'gpt-5.5' model is not supported when using Codex with a ChatGPT
account", reported as an agent run that failed with no error output. Nothing
had checked the pin against the account when it was saved, and nothing checks
it now that the account has moved on.

So every write of a ``codex_model`` goes through ``require_available_codex_model``:
an empty pin (the Codex profile's default) always passes, and any other must be
in the catalogue Codex lists for the account, hidden models included, since
Codex hides some it still runs. A pin that cannot be checked is refused too,
with the reason, rather than saved on trust.
"""

from __future__ import annotations

from loregarden.models.domain.enums import DiscoveryStatus
from loregarden.services.codex_discovery import (
    DISCOVERY_TIMEOUT_SECONDS,
    CodexModel,
    list_codex_models,
)
from loregarden.services.discovery_cache import ProbeAnswer, join_probes

#: How many models a refusal names, so a long catalogue cannot bury the reason.
_NAMED_CHOICES = 6


class CodexModelUnavailable(ValueError):
    """The pin is not one this Codex account can run, or could not be checked."""


def _settled_catalog() -> ProbeAnswer[CodexModel]:
    """The catalogue, waiting out a probe that is still listing it."""
    answer = list_codex_models()
    if answer.status != DiscoveryStatus.PROBING:
        return answer
    # A save is rare and the operator is waiting on its answer, so it may wait
    # for the probe the picker would not; one more second covers the handoff.
    join_probes(DISCOVERY_TIMEOUT_SECONDS + 1)
    return list_codex_models()


def _choices(models: list[CodexModel]) -> str:
    listed = [model.slug for model in models if model.listed] or [m.slug for m in models]
    if not listed:
        return "Codex lists no models for this account, so leave it on the profile default."
    shown = ", ".join(listed[:_NAMED_CHOICES])
    more = len(listed) - _NAMED_CHOICES
    return f"Pick one Codex lists: {shown}{f' and {more} more' if more > 0 else ''}."


def require_available_codex_model(model: str) -> str:
    """``model`` stripped, or ``CodexModelUnavailable`` saying why it cannot be saved."""
    pin = model.strip()
    if not pin:
        return pin
    answer = _settled_catalog()
    if answer.status == DiscoveryStatus.PROBING:
        raise CodexModelUnavailable(
            f"Codex model {pin!r} was not saved: Codex is still listing its models. "
            "Try again in a few seconds."
        )
    if answer.status == DiscoveryStatus.UNAVAILABLE:
        raise CodexModelUnavailable(
            f"Codex model {pin!r} was not saved: its availability could not be checked. "
            f"{answer.detail} Or leave it on the profile default."
        )
    if any(found.slug == pin for found in answer.found):
        return pin
    raise CodexModelUnavailable(
        f"Codex model {pin!r} is not available to the signed-in Codex account. "
        f"{_choices(answer.found)}"
    )
