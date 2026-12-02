"""What an agent's relay of the operator's words leaves on the answer (`operator_relay`).

Apart from the relay itself so the inbox's views can read it without importing
the orchestration the relay resolves through.
"""

from __future__ import annotations

import json
import logging
from enum import StrEnum

from loregarden.models.domain import Approval
from pydantic import BaseModel

logger = logging.getLogger(__name__)

#: `Approval.resolved_by` for an item an agent answered with the operator's words.
RESOLVED_BY_RELAY = "operator_relay"
#: Where the relay is recorded in `Approval.response_json`.
RELAY_KEY = "relayed"


class WordsSource(StrEnum):
    LOREGARDEN_CHAT = "loregarden_chat"
    OUTSIDE_LOREGARDEN = "outside_loregarden"


class RelayRecord(BaseModel):
    """What `response_json[RELAY_KEY]` holds, and what the inbox history shows."""

    operator_words: str
    source: WordsSource
    #: Who relayed it: the agent's own name for itself.
    relayed_by: str
    #: The chat message the words were found in; empty for an outside source.
    message_id: str = ""


def relay_record(approval: Approval) -> RelayRecord | None:
    """The relay an item was answered by, or None when a person (or automation) answered it."""
    if approval.resolved_by != RESOLVED_BY_RELAY:
        return None
    stored = json.loads(approval.response_json or "{}").get(RELAY_KEY)
    if stored is None:
        # `resolve` writes both in one commit, so this is a row edited by hand.
        logger.warning("approval %s is marked relayed but carries no relay record", approval.id)
        return None
    return RelayRecord.model_validate(stored)
