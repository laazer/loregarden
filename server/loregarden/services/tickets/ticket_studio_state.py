"""What a Ticket Studio session row carries, read back, and the caps on it.

The readers and the caps both the service and the prompt builder need, in one
place that imports neither of them. `ticket_studio_service` re-exports the names
callers already import from it.

`MAX_STUDIO_BRIEF_CHARS` is the one number here with an argument behind it. It
was 8,000, and the TinkerCG brief this control plane plans from is 11,444
characters (measured, artifact 4d618bf5-ed2a-450a-9533-5ee268715eb1): the scoper
read it with the last third replaced by an ellipsis, so no plan generated from it
could answer the brief's closing sections. The cap is RAISED past that measured
brief rather than removed — a brief larger than TinkerCG's is a new measurement,
not a guard to drop now — and the truncation it still applies is what keeps a
runaway brief out of the prompt.
"""

from __future__ import annotations

import json

from loregarden.models.domain import (
    TicketStudioDraftItem,
    TicketStudioPlanDocument,
    TicketStudioSession,
    TicketStudioSurveyFinding,
)

MAX_STUDIO_HISTORY_MESSAGES = 16
MAX_STUDIO_MESSAGE_CHARS = 3000
# Opens the user message that answering a round posts; marks it as a settled round.
ANSWERS_MESSAGE_HEADER = "Answers to your clarifying questions:"
#: Raised past the measured 11,444-char TinkerCG brief (see the module docstring),
#: not removed: the truncation below it is what keeps a runaway brief out of the
#: prompt, and a larger brief is a new measurement rather than a guard to drop.
MAX_STUDIO_BRIEF_CHARS = 12_000
SCOPE_REPLY_CAP = 200_000


SCOPE_JSON_SCHEMA = """```json
{
  "summary": "One paragraph overview of the scoped feature",
  "clarifying_questions": ["Optional questions for the operator"],
  "tickets": [
    {
      "ref": "feature-1",
      "work_item_type": "feature",
      "parent_ref": null,
      "title": "Short title",
      "description": "Problem statement and scope",
      "acceptance_criteria": ["Testable criterion"],
      "priority": 2,
      "workspace_slug": "",
      "depends_on": [],
      "related_to": []
    },
    {
      "ref": "cap-1",
      "work_item_type": "capability",
      "parent_ref": "feature-1",
      "title": "Capability slice",
      "description": "What this slice delivers",
      "acceptance_criteria": ["Criterion"],
      "priority": 2,
      "workspace_slug": "",
      "depends_on": ["feature-1"],
      "related_to": []
    }
  ],
  "documents": [
    {
      "ref": "doc-1",
      "ticket_ref": "feature-1",
      "kind": "architecture",
      "title": "Document title",
      "summary": "One or two sentences on what the document records"
    }
  ]
}
```"""


SURVEY_JSON_SCHEMA = """```json
{
  "summary": "What this reference repo is and how much of it is relevant here",
  "clarifying_questions": [],
  "findings": [
    {
      "ref": "find-1",
      "title": "Short name for the part",
      "repo_slug": "github.com/owner/repo",
      "source_paths": ["path/in/reference/repo", "another/path"],
      "what_it_gives": "The capability we would gain, in our terms",
      "fit": "How it lines up with our stack and where it would live here",
      "risks": "Licensing, dependencies, conflicts with what we already have",
      "verdict": "adopt | adapt | inspire | skip",
      "effort": "S | M | L"
    }
  ]
}
```"""


def load_survey(session_row: TicketStudioSession) -> list[TicketStudioSurveyFinding]:
    data = json.loads(session_row.survey_json or "[]")
    return [TicketStudioSurveyFinding.model_validate(item) for item in data]


def load_reference_repo_ids(session_row: TicketStudioSession) -> list[str]:
    data = json.loads(session_row.reference_repo_ids_json or "[]")
    return [str(item) for item in data]


def load_clarifying_answers(session_row: TicketStudioSession) -> list[str]:
    data = json.loads(session_row.clarifying_answers_json or "[]")
    return [str(item) for item in data]


def load_draft(session_row: TicketStudioSession) -> list[TicketStudioDraftItem]:
    data = json.loads(session_row.draft_json or "[]")
    return [TicketStudioDraftItem.model_validate(item) for item in data]


def load_plan_workspaces(session_row: TicketStudioSession) -> list[str]:
    """The workspaces this plan spans. Tolerant of a blank column: every session
    row written before the column existed carries "" and is read on every poll."""
    try:
        data = json.loads(session_row.plan_workspaces_json or "[]")
    except json.JSONDecodeError:
        # silent-ok: a pre-change row reads as "no plan set", which is what it is
        return []
    # The stored column, not a payload: a pre-change row carries "" and a
    # hand-edited one can carry anything; "no plan set" is the honest read of both.
    if not isinstance(data, list):  # py-org: allow-isinstance - stored column, not a payload
        return []
    return [str(item) for item in data]


def load_documents(session_row: TicketStudioSession) -> list[TicketStudioPlanDocument]:
    """The approved planning-document index, same tolerance as above."""
    try:
        data = json.loads(session_row.documents_json or "[]")
    except json.JSONDecodeError:
        # silent-ok: a pre-change row carries no document index, which is "[]"
        return []
    # Each ENTRY is parsed into TicketStudioPlanDocument below, which is where the
    # schema check belongs; this guard is only the stored column's own tolerance.
    if not isinstance(data, list):  # py-org: allow-isinstance - stored column, not a payload
        return []
    return [TicketStudioPlanDocument.model_validate(item) for item in data]
