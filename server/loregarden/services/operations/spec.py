"""What an operation is: one thing the control plane does, declared once.

Every transport (MCP, the CLI, REST) reaches an operation through
`operation_call`, never its handler directly, so an operation behaves the same
on each and turning one transport off is a line here, with its reason, rather
than a route nobody remembers to delete.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlmodel import Session


class Transport(StrEnum):
    """How a caller reached the control plane."""

    MCP = "mcp"
    #: `loregarden-cli.sh mcp call`: MCP's tool names, run in-process.
    CLI = "cli"
    REST = "rest"


class Effect(StrEnum):
    READ = "read"
    WRITE = "write"


class OperationId(StrEnum):
    #: What an agent reads before acting on a ticket: position, requirement,
    #: blockers, documents.
    TICKET_BRIEF = "ticket_brief"
    #: Where a ticket sits in its workflow, with its edges and active run.
    TICKET_STATE = "ticket_state"
    #: The ticket page's view: the summary plus artifacts, transitions, runtime
    #: and delivery.
    TICKET_DETAIL = "ticket_detail"
    #: An agent's ticket lookup: short rows to choose from.
    TICKET_SEARCH = "ticket_search"
    #: The board's ticket list: full summaries, filtered and optionally paged.
    TICKET_SUMMARIES = "ticket_summaries"
    #: Which documents describe a ticket, up its ancestors, without bodies.
    ARTIFACT_INDEX = "artifact_index"
    #: Every artifact on one ticket, newest first, for the Artifacts tab.
    ARTIFACT_FEED = "artifact_feed"
    #: One artifact of one ticket with its whole content, past the feed's bound.
    ARTIFACT_DETAIL = "artifact_detail"
    #: The screenshots agents attached as evidence on one ticket, for chat's Artifacts tab.
    TICKET_VISUALS = "ticket_visuals"
    #: One ticket's criteria with how each was answered for, for its Criteria card.
    TICKET_CRITERIA = "ticket_criteria"
    #: Start a ticket's orchestration on the profile's driver, admitted to a lane.
    ORCHESTRATION_START = "orchestration_start"
    #: The calls a run makes back as it works (`run_callbacks.py`).
    STAGE_START = "stage_start"
    STAGE_COMPLETE = "stage_complete"
    STAGE_SKIP = "stage_skip"
    TICKET_BLOCK = "ticket_block"
    ARTIFACT_ATTACH = "artifact_attach"
    APPROVAL_REQUEST = "approval_request"
    ORCHESTRATION_COMPLETE = "orchestration_complete"
    #: A run declares the files it is about to change (`path_claim_operations.py`).
    PATHS_CLAIM = "paths_claim"
    TICKET_SIBLING_CLAIMS = "ticket_sibling_claims"
    HANDOFF_FEED = "handoff_feed"
    #: A piece's conceptual flag, set or cleared (`conceptual.py`): the
    #: recorded "resolved" moment, which is why it is not part of the patch.
    PIECE_CONCEPTUAL_SET = "piece_conceptual_set"
    #: The edges between tickets (`ticket_links.py`).
    TICKET_DEPENDENCY_ADD = "ticket_dependency_add"
    TICKET_DEPENDENCY_REMOVE = "ticket_dependency_remove"
    TICKET_RELATION_ADD = "ticket_relation_add"
    TICKET_RELATION_REMOVE = "ticket_relation_remove"
    #: The merge queue (`merge_queue_ops.py`): read it, put a PR in it, and
    #: withdraw or retry an entry.
    MERGE_QUEUE_READ = "merge_queue_read"
    MERGE_QUEUE_ENQUEUE = "merge_queue_enqueue"
    MERGE_QUEUE_ENTRY_ACTION = "merge_queue_entry_action"
    #: An initiative's membership and plan (`initiatives.py`).
    INITIATIVE_MEMBER_ADD = "initiative_member_add"
    INITIATIVE_MEMBER_REMOVE = "initiative_member_remove"
    INITIATIVE_PLAN = "initiative_plan"
    #: Any plan root's autopilot: an initiative, a milestone or a parent ticket.
    PLAN_AUTOPILOT_SET = "plan_autopilot_set"
    #: The Initiatives page's switch, which takes an initiative and nothing else.
    INITIATIVE_AUTOPILOT_SET = "initiative_autopilot_set"
    #: The Finish card's Drive switch: wake the triage thread when the initiative stalls.
    INITIATIVE_DRIVE_SET = "initiative_drive_set"
    INITIATIVE_WORK_START = "initiative_work_start"
    #: An initiative's structure archetype, re-chosen by an explicit action
    #: (`archetype.py`). The choice is recorded so it does not flip as pieces
    #: are added, which is why it is an operation and not a patch field.
    INITIATIVE_ARCHETYPE_SET = "initiative_archetype_set"
    INITIATIVE_NEEDS_PERSON = "initiative_needs_person"
    #: Cycles spent, and the appetite the blueprint is shaped to
    #: (`lg-cycles-one-2852`). The read is offered to agents on the plan tool;
    #: the two writes are the dialogs', deliberately not an agent's.
    INITIATIVE_CYCLES = "initiative_cycles"
    INITIATIVE_APPETITE_SET = "initiative_appetite_set"
    INITIATIVE_BASELINE_ACCEPT = "initiative_baseline_accept"
    #: Near-twins unified to the stricter rule (`ticket_requeue.py`,
    #: `memory_discredit.py`, `survey_queue.py`, `research_record.py`).
    TICKET_REQUEUE = "ticket_requeue"
    MEMORY_DISCREDIT = "memory_discredit"
    SURVEY_QUEUE = "survey_queue"
    RESEARCH_RECORD = "research_record"
    #: Memory, docker capacity, disk, GitHub issues and workspace integration
    #: (`memory_operations.py`, `docker_capacity_operations.py`,
    #: `disk_operations.py`, `github_issue_operations.py`,
    #: `organization_operations.py`).
    MEMORY_STATUS = "memory_status"
    MEMORY_RELATION_CREATE = "memory_relation_create"
    DOCKER_CAPACITY_STATUS = "docker_capacity_status"
    #: The board as the page reads it: no poll, no measuring; a read.
    DOCKER_CAPACITY_BOARD = "docker_capacity_board"
    DOCKER_LEASE_FORCE_RELEASE = "docker_lease_force_release"
    DOCKER_LEASE_PRIORITIZE = "docker_lease_prioritize"
    #: What each pre-push command of a workspace reserves
    #: (`push_footprint_operations.py`).
    PUSH_FOOTPRINTS = "push_footprints"
    PUSH_FOOTPRINT_SET = "push_footprint_set"
    #: A workspace's provider fallback chain (`fallback_chain_operations.py`).
    FALLBACK_CHAIN = "fallback_chain"
    FALLBACK_CHAIN_SET = "fallback_chain_set"
    PROVIDER_UNAVAILABILITY_CLEAR = "provider_unavailability_clear"
    #: How a workspace's fresh worktrees are provisioned (`worktree_setup_operations.py`).
    WORKTREE_SETUP = "worktree_setup"
    WORKTREE_SETUP_SET = "worktree_setup_set"
    #: Clear failed nightly canaries' tickets (`canary_purge_operations.py`).
    CANARY_PURGE = "canary_purge"
    #: Remove a closed ticket's unlanded checkout on demand
    #: (`ticket_checkout_release_operations.py`).
    TICKET_CHECKOUT_RELEASE = "ticket_checkout_release"
    #: An agent's one-call answer about disk use; may start a scan.
    DISK_USAGE = "disk_usage"
    DISK_OVERVIEW = "disk_overview"
    DISK_SCAN = "disk_scan"
    DISK_TREE = "disk_tree"
    #: Operator interventions per finished ticket, by cause (`intervention_operations.py`).
    INTERVENTION_METRIC = "intervention_metric"
    #: A chat wait's log, for its card's log modal (`chat_wait_operations.py`).
    CHAT_WAIT_LOG = "chat_wait_log"
    #: A Home chat thread's older messages, for "Load earlier" (`chat_history_operations.py`).
    CHAT_MESSAGES_BEFORE = "chat_messages_before"
    #: Which archive a Home chat thread lives in, for a `/chat/<id>` link (`chat_history_operations.py`).
    CHAT_THREAD_SCOPE = "chat_thread_scope"
    #: An image a Home chat turn stores to show, and the page reading it (`chat_capture_operations.py`).
    CHAT_CAPTURE_STORE = "chat_capture_store"
    CHAT_CAPTURE = "chat_capture"
    #: Which commit the server booted on and the page loaded (`version_operations.py`).
    RUNNING_VERSION = "running_version"
    #: Whether an update is on its way and holds new work, for the top bar (`version_operations.py`).
    SERVER_UPDATE = "server_update"
    #: Claude Code's interactive login, from Settings (`claude_login_operations.py`).
    CLAUDE_LOGIN = "claude_login"
    CLAUDE_LOGIN_START = "claude_login_start"
    CLAUDE_LOGIN_CODE = "claude_login_code"
    CLAUDE_LOGIN_CANCEL = "claude_login_cancel"
    #: Nightly canary history for the Workspaces table and a dashboard (`canary_operations.py`).
    CANARIES = "canaries"
    WORKSPACE_CANARIES = "workspace_canaries"
    #: The operator's switch for every workspace's canary, from Settings (`canary_operations.py`).
    CANARY_SETTING = "canary_setting"
    CANARY_SETTING_SET = "canary_setting_set"
    #: An agent's live prompt beside its file, and the file's text put back
    #: (`studio_role_file_operations.py`).
    STUDIO_ROLE_FILE_COMPARE = "studio_role_file_compare"
    STUDIO_ROLE_FILE_USE = "studio_role_file_use"
    #: A skill's use, what of it reaches an agent, and its live text against its file
    #: (`studio_skill_operations.py`).
    STUDIO_SKILL_USAGE = "studio_skill_usage"
    STUDIO_SKILL_PROMPT = "studio_skill_prompt"
    STUDIO_SKILL_FILE_COMPARE = "studio_skill_file_compare"
    STUDIO_SKILL_FILE_USE = "studio_skill_file_use"
    #: A workspace's test-time trend, for its Metrics page (`workspace_metrics_operations.py`).
    WORKSPACE_METRICS = "workspace_metrics"
    #: Whether a workspace's own dev server answers, for its dashboard's Preview
    #: section (`workspace_preview_operations.py`).
    WORKSPACE_PREVIEW_STATUS = "workspace_preview_status"
    #: The `loregarden_sync_github_issues` tool, dispatching on its action.
    GITHUB_ISSUES = "github_issues"
    GITHUB_ISSUE_LINK = "github_issue_link"
    GITHUB_ISSUE_PUBLISH = "github_issue_publish"
    GITHUB_ISSUE_SYNC = "github_issue_sync"
    GITHUB_ISSUES_SYNC_WORKSPACE = "github_issues_sync_workspace"
    ORGANIZATION_CHECK = "organization_check"
    WORKSPACE_INTEGRATION = "workspace_integration"
    WORKSPACE_INTEGRATION_INSTALL = "workspace_integration_install"
    #: Registering a workspace, and making its repository runnable
    #: (`workspace_operations.py`): the row, the button's one-shot creation, and
    #: the re-runnable ladder an agent or the CLI drives.
    WORKSPACE_CREATE = "workspace_create"
    WORKSPACE_REPOSITORY_CREATE = "workspace_repository_create"
    WORKSPACE_BOOTSTRAP = "workspace_bootstrap"
    #: Filing a ticket and editing one (`ticket_writes.py`), and merging its PR
    #: (`pull_request_merges.py`).
    TICKET_CREATE = "ticket_create"
    TICKET_UPDATE = "ticket_update"
    TICKET_WORKFLOW_SET = "ticket_workflow_set"
    TICKET_PULL_REQUEST_MERGE = "ticket_pull_request_merge"
    #: Bringing a tree's integration branch up to its base on request
    #: (`integration_branch_repairs.py`): what a conflict card needs.
    INTEGRATION_BRANCH_REPAIR = "integration_branch_repair"
    #: Recording the base commit that delivered a ticket closed as already
    #: shipped under another ticket (`delivery_operations.py`).
    DELIVERY_RECORD = "delivery_record"
    #: A workflow agent's question, carried on past with a default
    #: (`operator_questions.py`), and the list a ticket shows of them.
    OPERATOR_QUESTION_ASK = "operator_question_ask"
    OPERATOR_QUESTION_LIST = "operator_question_list"
    #: An agent answering an inbox item with the operator's own words.
    APPROVAL_RELAY = "approval_relay"
    #: The asserted-not-proven debt class (`asserted_claims.py`): write one
    #: member, and read the class.
    ASSERTED_CLAIM_RECORD = "asserted_claim_record"
    ASSERTED_CLAIMS_OPEN = "asserted_claims_open"
    #: A stage run's question to an earlier stage on its ticket (`stage_asks.py`).
    STAGE_ASK = "stage_ask"
    #: The Review page: the queue, a capture, and the build launcher and try-it
    #: request a person drives (`review_operations.py`).
    REVIEW_QUEUE = "review_queue"
    REVIEW_CAPTURE = "review_capture"
    REVIEW_LAUNCH_STATUS = "review_launch_status"
    REVIEW_LAUNCH = "review_launch"
    REVIEW_LAUNCH_STOP = "review_launch_stop"
    REVIEW_TRY = "review_try"
    #: The Schedule page's waits: the board, and waking a parked ticket now
    #: (`wait_operations.py`).
    WAITING_BOARD = "waiting_board"
    WAIT_WAKE = "wait_wake"
    REVIEW_PREVIEW_STATUS = "review_preview_status"
    REVIEW_PREVIEW_START = "review_preview_start"
    REVIEW_CAPTURE_PAGES = "review_capture_pages"
    #: The three records a stage writes and a `missing_*` hold reads back
    #: (`visual_qa_operations.py`, `ux_answers_operations.py`,
    #: `fix_coverage_operations.py`). Each is refused ON WRITE with its ticket
    #: named, which is what `Operation.ticket_named_refusal` below exists for.
    VISUAL_QA_RESULT_RECORD = "visual_qa_result_record"
    UX_ANSWERS_RECORD = "ux_answers_record"
    FIX_COVERAGE_RECORD = "fix_coverage_record"
    #: What the detached-start path is holding right now: runs, workers,
    #: engines (`detached_orchestration_operations.py`).
    DETACHED_ORCHESTRATIONS = "detached_orchestrations"
    FRICTION_RECORD = "friction_record"
    #: The correctness twin of `FRICTION_RECORD`: a defect in work the pipeline
    #: completed (`wrong_result_operations.py`). Two records, two tables, two
    #: queries — neither reading the other's rows.
    WRONG_RESULT_RECORD = "wrong_result_record"
    #: Which ticket a chat turn's work belongs to, so the commit the rail
    #: publishes carries that ticket's trailer (`chat_ticket_operations.py`).
    CHAT_TURN_TICKET_DECLARE = "chat_turn_ticket_declare"
    FRICTION_EVIDENCE_READ = "friction_evidence_read"
    #: A defect seen again, recorded on the open ticket it was filed as
    #: (`finding_occurrence_operations.py`).
    FINDING_OCCURRENCE_RECORD = "finding_occurrence_record"

    #: What the shared UI library already provides, read at decision time rather
    #: than rendered into every prompt (`block_catalog_operations.py`).
    BLOCK_CATALOG_READ = "block_catalog_read"

    #: A stage run finding code through the index and spending its document
    #: budget (`retrieval_operations.py`).
    CODE_RETRIEVE = "code_retrieve"

    #: A ticket tree Baxter proposed in a chat, and the operator's review of it
    #: (`ticket_plan_operations.py`): propose, read, edit, create.
    TICKET_PLAN_PROPOSE = "ticket_plan_propose"
    TICKET_PLAN_READ = "ticket_plan_read"
    TICKET_PLAN_DRAFT_UPDATE = "ticket_plan_draft_update"
    TICKET_PLAN_COMMIT = "ticket_plan_commit"

    #: Re-deriving and storing one document's anchor set
    #: (`document_reanchor_operations.py`), run by the MCP tool and the
    #: artifact's REST route alike.
    DOCUMENT_REANCHOR = "document_reanchor"
    #: Agent Studio Rules tab, one rule's broken runs, and index Rule-break counts
    #: (`agent_rules_operations.py`). Fill writes on first read.
    AGENT_RULES_VIEW = "agent_rules_view"
    AGENT_RULE_BREAKS = "agent_rule_breaks"
    AGENT_RULE_BREAK_INDEX = "agent_rule_break_index"
    AGENT_RULE_CHECK_SAVE = "agent_rule_check_save"
    AGENT_RULE_CHECK_OFF = "agent_rule_check_off"
    AGENT_RULE_CHECK_TRY = "agent_rule_check_try"
    AGENT_RULE_CHOICES = "agent_rule_choices"
    AGENT_RULE_ADD = "agent_rule_add"


@dataclass(frozen=True)
class TicketNamedRefusal:
    """An operation's declaration that its args refusals name its ticket.

    `run_operation` validates before the handler runs, so a `ValidationError`
    ordinarily carries no ticket id. A record that is refused on write owes the
    opposite contract: the stage that sent the bad payload must be told, in the
    same turn, which ticket was not recorded — otherwise a half-read record
    fails later and blames the wrong stage.

    Declared here rather than sniffed from a `ticket_id` key in the arguments.
    16 operations take a `ticket_id`, and a sniff would change the exception
    type and the message of every one of them, and put a database read on ~20
    failure paths, with no test asking for it.
    """

    #: The argument that names the ticket.
    ticket_arg: str
    #: The words the refusal opens with: "<subject> for <external id> not
    #: recorded: <reason>; <reason>". One subject per operation, because one
    #: hardcoded wording in `run_operation` would misname two of the three.
    subject: str


@dataclass(frozen=True)
class Caller:
    transport: Transport
    #: A run Loregarden itself supervises (MCP's `X-Loregarden-Orchestrated`).
    orchestrated: bool = False
    #: The supervised agent run whose MCP config made the call, when known.
    run_id: str = ""


@dataclass(frozen=True)
class Operation:
    id: OperationId
    effect: Effect
    #: Validates the caller's arguments; every transport passes the same model.
    args: type[BaseModel]
    #: Called with the session, the validated args and the caller.
    handler: Callable[[Session, Any, Caller], Any]
    #: Transports this operation is not offered on, each with the reason. An
    #: absent transport is offered, and must be bound (`test_operations.py`).
    unavailable_on: Mapping[Transport, str] = field(default_factory=dict)
    #: How a transport words the handler's result, where its callers have always
    #: been answered in their own shape (an agent with the state payload, the
    #: ticket page with its detail). The effect is one; the reply is the
    #: transport's. A transport absent here gets the result as it is.
    replies: Mapping[Transport, Callable[[Session, Any], Any]] = field(default_factory=dict)
    #: Opt in to naming this operation's ticket when its args are refused. None
    #: — the default, and ~20 operations' answer — leaves the validation-failure
    #: path byte-identical: the raw `ValidationError`, and no ticket resolved.
    ticket_named_refusal: TicketNamedRefusal | None = None


class OperationUnavailable(Exception):  # noqa: N818 — reads as the condition, like StopIteration
    """The operation is not offered on the caller's transport."""

    def __init__(self, operation: OperationId, transport: Transport, reason: str) -> None:
        super().__init__(f"{operation} is not available over {transport}: {reason}")
        self.operation = operation
        self.transport = transport
        self.reason = reason


class ReadOperationWrote(RuntimeError):  # noqa: N818 — reads as the condition
    """A read operation tried to write. Raised where reads are strict (tests)."""
