"""Closed-label decision shapes and unavailable reasons (lg-code-knowledge-1140).

The answer is a distribution over caller-supplied labels from one-token
logprobs — never parsed generated text. These enums are the closed vocabularies
that surface carries.
"""

from __future__ import annotations

from enum import Enum


class DecisionShape(str, Enum):
    """How the caller-supplied labels are interpreted."""

    BINARY = "binary"
    SCORE = "score"
    CHOICE = "choice"


class DecisionStatus(str, Enum):
    """Whether a readout produced a usable distribution."""

    OK = "ok"
    UNAVAILABLE = "unavailable"


class UnavailableReason(str, Enum):
    """Why a closed decision could not be read — never renormalised away."""

    BACKEND_UNREACHABLE = "backend_unreachable"
    LOGPROBS_UNSUPPORTED = "logprobs_unsupported"
    OFF_LABEL_MASS = "off_label_mass"
    BACKEND_ERROR = "backend_error"
