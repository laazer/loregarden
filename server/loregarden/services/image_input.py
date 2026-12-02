"""Which harness actually shows an agent the pixels of an image it reads.

On blob-sprite-studio-189 visual review ran on cursor (model "Auto"). Cursor's
read tool handed the model a text description of each PNG, not the image: its
reasoning reads "the image descriptions show…", and one description called a
transparent sheet "solid black". It passed the sheet against criteria it could
not see, and wrote the ticket's own wardrobe words into its verdict as if it had
looked (run cb4b006e, 2026-12-01).

An agent whose job is judging images must run where it sees them, so this
module reroutes it to Claude when the harness the tiers chose cannot show it
pixels, and says so in the run's log (`image_input_reroute_note`).
"""

from __future__ import annotations

from loregarden.models.domain.enums import CliAdapter

#: Agents whose verdict is a judgment of what an image looks like.
IMAGE_JUDGING_AGENTS = frozenset({"visual_qa"})

#: Harnesses known to put an image's pixels in front of the model. Only Claude
#: has been checked; a cursor model, codex or opencode joins this set when a run
#: transcript shows it received the image rather than a description of it.
ADAPTERS_WITH_IMAGE_INPUT = frozenset({CliAdapter.CLAUDE.value})

#: Harnesses that are not a model at all (the in-process runner), left alone.
_NOT_A_MODEL = frozenset({CliAdapter.LOCAL.value})


def needs_image_reroute(agent_id: str, adapter: str) -> bool:
    """True when ``agent_id`` judges images and ``adapter`` would not show them."""
    if agent_id not in IMAGE_JUDGING_AGENTS:
        return False
    return adapter not in ADAPTERS_WITH_IMAGE_INPUT and adapter not in _NOT_A_MODEL


def image_input_adapter(agent_id: str, adapter: str) -> str:
    """The harness ``agent_id`` should run on, given the one the tiers chose."""
    return CliAdapter.CLAUDE.value if needs_image_reroute(agent_id, adapter) else adapter


def image_input_reroute_note(agent_id: str, tiers_adapter: str) -> str:
    """The run-log line for a reroute, or "" when the tiers' choice stood."""
    if not needs_image_reroute(agent_id, tiers_adapter):
        return ""
    return (
        f"Agent '{agent_id}' judges images, and {tiers_adapter} is not known to show the "
        "model an image's pixels (cursor 'Auto' hands it a text description), so this run "
        "uses claude. Set LOREGARDEN_CLI_ADAPTER to force a harness regardless."
    )


__all__ = [
    "ADAPTERS_WITH_IMAGE_INPUT",
    "IMAGE_JUDGING_AGENTS",
    "image_input_adapter",
    "image_input_reroute_note",
    "needs_image_reroute",
]
