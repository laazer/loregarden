"""How long a person's answer to a card that would otherwise be filed again stands.

Reject decides: the card stays away until something about the work changes.
Ignore puts it off. Work left waiting behind an ignored card is work nobody can
see, so the card comes back while its cause is still there.
"""

from __future__ import annotations

from datetime import timedelta

from loregarden.models.domain import Approval, ApprovalStatus
from loregarden.models.domain.enums import comparable_utc, utcnow

#: How long an ignored card stays away.
ASK_AGAIN_AFTER = timedelta(days=3)


def answer_stands(card: Approval) -> bool:
    """Whether a person's answer to ``card`` still keeps it from being filed again."""
    if card.status is ApprovalStatus.PENDING:
        return False
    if card.status is not ApprovalStatus.IGNORED or card.resolved_at is None:
        return True
    return utcnow() - comparable_utc(card.resolved_at) < ASK_AGAIN_AFTER
