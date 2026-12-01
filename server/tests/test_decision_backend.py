"""AC9 — LmStudioBackend: one-token logprobs, never message.content.

HTTP boundary only. ImportError until services/decision_backend.py lands.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def _backend():
    from loregarden.services import decision_backend as module

    return module


def _closed():
    from loregarden.services import closed_decision as module

    return module


def _enums():
    from loregarden.models.domain import decision_enums as module

    return module


def _binary_book():
    mod = _closed()
    enums = _enums()
    return mod.Codebook(shape=enums.DecisionShape.BINARY, labels=("yes", "no"))


def test_backend_posts_max_tokens_one_and_logprobs_true():
    """AC9 — exactly-one-token: POST body has max_tokens=1 and logprobs=true.

    Weakness killed: max_tokens>1 or logprobs omitted, then parsing content.
    """
    backend_mod = _backend()
    captured: dict = {}

    def fake_post(url, *, json=None, timeout=None, **_kw):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "logprobs": {
                        "content": [
                            {
                                "token": "yes",
                                "top_logprobs": [
                                    {"token": "yes", "logprob": -0.1},
                                    {"token": "no", "logprob": -2.0},
                                ],
                            }
                        ]
                    },
                    "message": {"content": "yes I am sure about this"},
                }
            ]
        }
        return resp

    be = backend_mod.LmStudioBackend(base_url="http://127.0.0.1:1234", model="test")
    with patch.object(backend_mod, "http_post", fake_post):
        be.decide(_binary_book(), prompt="answer yes or no")
    assert captured["json"]["max_tokens"] == 1
    assert captured["json"]["logprobs"] is True


def test_backend_reads_logprobs_not_message_content():
    """AC9 — logprobs-not-content: never reads message.content for the answer.

    Weakness killed: trusting content='no' while logprobs peak on 'yes'.
    """
    backend_mod = _backend()

    def fake_post(url, *, json=None, timeout=None, **_kw):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "logprobs": {
                        "content": [
                            {
                                "token": "yes",
                                "top_logprobs": [
                                    {"token": "yes", "logprob": -0.05},
                                    {"token": "no", "logprob": -3.0},
                                ],
                            }
                        ]
                    },
                    # Content lies; logprobs do not.
                    "message": {"content": "no"},
                }
            ]
        }
        return resp

    be = backend_mod.LmStudioBackend(base_url="http://127.0.0.1:1234", model="test")
    with patch.object(backend_mod, "http_post", fake_post):
        result = be.decide(_binary_book(), prompt="answer yes or no")
    assert result.status.name == "OK"
    assert result.probabilities["yes"] > result.probabilities["no"]
    # Must not have chosen from content.
    assert getattr(result, "chosen_from_content", False) is False


def test_logprobs_unsupported_returns_unavailable_never_uniform():
    """AC9 — unsupported ≠ uniform: LOGPROBS_UNSUPPORTED, never fake equal probs.

    Weakness killed: returning {yes: 0.5, no: 0.5} when the API omits logprobs.
    """
    backend_mod = _backend()

    def fake_post(url, *, json=None, timeout=None, **_kw):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"choices": [{"message": {"content": "yes"}, "logprobs": None}]}
        return resp

    be = backend_mod.LmStudioBackend(base_url="http://127.0.0.1:1234", model="test")
    with patch.object(backend_mod, "http_post", fake_post):
        result = be.decide(_binary_book(), prompt="answer yes or no")
    assert result.status.name == "UNAVAILABLE"
    assert result.reason.name == "LOGPROBS_UNSUPPORTED"
    probs = result.probabilities or {}
    assert probs != {"yes": 0.5, "no": 0.5}


def test_unreachable_backend_returns_backend_unreachable():
    """AC9 — unreachable → BACKEND_UNREACHABLE with reason, never uniform fake."""
    backend_mod = _backend()

    def fake_post(*_a, **_k):
        raise ConnectionError("refused")

    be = backend_mod.LmStudioBackend(base_url="http://127.0.0.1:9", model="test")
    with patch.object(backend_mod, "http_post", fake_post):
        result = be.decide(_binary_book(), prompt="answer yes or no")
    assert result.status.name == "UNAVAILABLE"
    assert result.reason.name == "BACKEND_UNREACHABLE"


def test_top_logprobs_cap_is_measured_not_claimed_255():
    """AC9 — cap is the measured top_logprobs limit, not 255.

    Weakness killed: documenting 'up to 255 options' when the API caps far lower.
    """
    backend_mod = _backend()
    assert hasattr(backend_mod, "MEASURED_TOP_LOGPROBS_CAP")
    assert backend_mod.MEASURED_TOP_LOGPROBS_CAP != 255
    assert backend_mod.MEASURED_TOP_LOGPROBS_CAP > 0
