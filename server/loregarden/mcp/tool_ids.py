"""Canonical Loregarden MCP tool ids.

One ``StrEnum`` is the source of truth for tool names. Policy sets (stage
defaults, auto-approve, orchestrated deny, …) are groupings of those members —
not parallel string lists that drift out of sync.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum


class McpTool(StrEnum):
    """Every Loregarden MCP tool the control plane exposes."""

    GET_TICKET = "loregarden_get_ticket"
    LIST_TICKETS = "loregarden_list_tickets"
    GET_TICKET_BY_EXTERNAL = "loregarden_get_ticket_by_external"
    START_ORCHESTRATION = "loregarden_start_orchestration"
    START_STAGE = "loregarden_start_stage"
    COMPLETE_STAGE = "loregarden_complete_stage"
    BEGIN_EXTERNAL_STAGE = "loregarden_begin_external_stage"
    FINISH_EXTERNAL_STAGE = "loregarden_finish_external_stage"
    SKIP_STAGE = "loregarden_skip_stage"
    BLOCK_TICKET = "loregarden_block_ticket"
    ATTACH_EVIDENCE = "loregarden_attach_evidence"
    ATTACH_ARTIFACT = "loregarden_attach_artifact"
    RECORD_UX_ANSWERS = "loregarden_record_ux_answers"
    CLAIM_PATHS = "loregarden_claim_paths"
    RECORD_VISUAL_QA_RESULT = "loregarden_record_visual_qa_result"
    RECORD_FIX_COVERAGE = "loregarden_record_fix_coverage"
    ASK_OPERATOR = "loregarden_ask_operator"
    LIST_OPERATOR_QUESTIONS = "loregarden_list_operator_questions"
    RELAY_OPERATOR_ANSWER = "loregarden_relay_operator_answer"
    RECORD_ASSERTED_NOT_PROVEN = "loregarden_record_asserted_not_proven"
    OPEN_CLAIMS = "loregarden_open_claims"
    WRITE_DOCUMENT = "loregarden_write_document"
    LIST_ARTIFACTS = "loregarden_list_artifacts"
    READ_ARTIFACT = "loregarden_read_artifact"
    REQUEST_APPROVAL = "loregarden_request_approval"
    COMPLETE_ORCHESTRATION = "loregarden_complete_orchestration"
    UPDATE_TICKET = "loregarden_update_ticket"
    SET_TICKET_CONCEPTUAL = "loregarden_set_ticket_conceptual"
    LINK_DEPENDENCY = "loregarden_link_dependency"
    UNLINK_DEPENDENCY = "loregarden_unlink_dependency"
    LINK_RELATION = "loregarden_link_relation"
    UNLINK_RELATION = "loregarden_unlink_relation"
    CREATE_TICKET = "loregarden_create_ticket"
    MOVE_TICKET_WORKSPACE = "loregarden_move_ticket_workspace"
    SET_TICKET_WORKFLOW = "loregarden_set_ticket_workflow"
    REQUEUE_TICKET = "loregarden_requeue_ticket"
    PIN_STAGE_AGENT = "loregarden_pin_stage_agent"
    LAND_TICKET = "loregarden_land_ticket"
    REPAIR_INTEGRATION_BRANCH = "loregarden_repair_integration_branch"
    RECORD_DELIVERY = "loregarden_record_delivery"
    MERGE_PULL_REQUEST = "loregarden_merge_pull_request"
    MERGE_QUEUE_STATUS = "loregarden_merge_queue_status"
    ENQUEUE_MERGE = "loregarden_enqueue_merge"
    DEQUEUE_MERGE = "loregarden_dequeue_merge"
    SUPERSEDE_TICKET = "loregarden_supersede_ticket"
    DECIDE_FINDING = "loregarden_decide_finding"
    SETTLE_CRITERION = "loregarden_settle_criterion"
    MEMORY_STATUS = "loregarden_memory_status"
    APPEND_LEARNING = "loregarden_append_learning"
    UPSERT_MEMORY = "loregarden_upsert_memory"
    UPSERT_BLOG_POST = "loregarden_upsert_blog_post"
    APPEND_CHECKPOINT = "loregarden_append_checkpoint"
    WRITE_HANDOFF = "loregarden_write_handoff"
    SEARCH_PRIOR_WORK = "loregarden_search_prior_work"
    SEARCH_MEMORY = "loregarden_search_memory"
    CREATE_MEMORY_RELATION = "loregarden_create_memory_relation"
    CHECK_ORGANIZATION = "loregarden_check_organization"
    CREATE_WORKSPACE = "loregarden_create_workspace"
    BOOTSTRAP_WORKSPACE = "loregarden_bootstrap_workspace"
    DOCTOR = "loregarden_doctor"
    DISK_USAGE = "loregarden_disk_usage"
    INTERVENTION_METRIC = "loregarden_intervention_metric"
    BRANCH_MOVES = "loregarden_branch_moves"
    DEFER_TICKET = "loregarden_defer_ticket"
    FETCH_REFERENCE = "loregarden_fetch_reference"
    SEARCH_REFERENCE = "loregarden_search_reference"
    SURVEY_QUEUE = "loregarden_survey_queue"
    SURVEY_PASS = "loregarden_survey_pass"
    SURVEY_RECORD = "loregarden_survey_record"
    SURVEY_WRITE = "loregarden_survey_write"
    RESEARCH_REPO = "loregarden_research_repo"
    RESEARCH_RECORD = "loregarden_research_record"
    RESERVE_DOCKER_CAPACITY = "loregarden_reserve_docker_capacity"
    RENEW_DOCKER_LEASE = "loregarden_renew_docker_lease"
    RELEASE_DOCKER_CAPACITY = "loregarden_release_docker_capacity"
    DOCKER_CAPACITY_STATUS = "loregarden_docker_capacity_status"
    FORCE_RELEASE_DOCKER_LEASE = "loregarden_force_release_docker_lease"
    PRIORITIZE_CAPACITY_LEASE = "loregarden_prioritize_capacity_lease"
    PUSH_FOOTPRINTS = "loregarden_push_footprints"
    SET_PUSH_FOOTPRINT = "loregarden_set_push_footprint"
    FALLBACK_CHAIN = "loregarden_fallback_chain"
    SET_FALLBACK_CHAIN = "loregarden_set_fallback_chain"
    CLEAR_PROVIDER_UNAVAILABLE = "loregarden_clear_provider_unavailable"
    WORKTREE_SETUP = "loregarden_worktree_setup"
    SET_WORKTREE_SETUP = "loregarden_set_worktree_setup"
    PURGE_FAILED_CANARIES = "loregarden_purge_failed_canaries"
    LIST_INSTANCES = "loregarden_list_instances"
    LIST_UI_ACTIONS = "loregarden_list_ui_actions"
    INVOKE_UI_ACTION = "loregarden_invoke_ui_action"
    LAUNCH_INSTANCE = "loregarden_launch_instance"
    INSTANCE_STATUS = "loregarden_instance_status"
    RESTART_INSTANCE = "loregarden_restart_instance"
    STOP_INSTANCE = "loregarden_stop_instance"
    SYNC_GITHUB_ISSUES = "loregarden_sync_github_issues"
    GET_INITIATIVE_PLAN = "loregarden_get_initiative_plan"
    PROPOSE_INITIATIVE_SCHEDULE = "loregarden_propose_initiative_schedule"
    SET_INITIATIVE_AUTOPILOT = "loregarden_set_initiative_autopilot"
    START_INITIATIVE_WORK = "loregarden_start_initiative_work"
    MARK_NEEDS_PERSON = "loregarden_mark_needs_person"
    ADD_INITIATIVE_MEMBER = "loregarden_add_initiative_member"
    REMOVE_INITIATIVE_MEMBER = "loregarden_remove_initiative_member"
    SET_INITIATIVE_ARCHETYPE = "loregarden_set_initiative_archetype"
    PROPOSE_FEATURE_CRITERIA = "loregarden_propose_feature_criteria"
    REGISTER_CHAT_WAIT = "loregarden_register_chat_wait"
    ASK_EARLIER_STAGE = "loregarden_ask_earlier_stage"
    LIST_BLOCKS = "loregarden_list_blocks"
    FIND_CODE = "loregarden_find_code"
    RELEASE_TICKET_CHECKOUT = "loregarden_release_ticket_checkout"
    RECORD_FRICTION = "loregarden_record_friction"
    RECORD_WRONG_RESULT = "loregarden_record_wrong_result"
    DECLARE_TURN_TICKET = "loregarden_declare_turn_ticket"
    ATTACH_CHAT_IMAGE = "loregarden_attach_chat_image"
    RECORD_OCCURRENCE = "loregarden_record_occurrence"
    PROPOSE_TICKET_PLAN = "loregarden_propose_ticket_plan"
    REANCHOR_DOCUMENT = "loregarden_reanchor_document"

    @classmethod
    def try_parse(cls, name: str) -> McpTool | None:
        try:
            return cls(name)
        except ValueError:
            return None


def mcp_tool_values(tools: Iterable[McpTool]) -> list[str]:
    """Stable ``list[str]`` for JSON / CLI argv / DB columns."""
    return [tool.value for tool in tools]


# --- Grant defaults (what an agent is offered) --------------------------------

#: The reference survey's tools (`mcp.survey_tools`).
SURVEY_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.SURVEY_QUEUE,
    McpTool.SURVEY_PASS,
    McpTool.SURVEY_RECORD,
    McpTool.SURVEY_WRITE,
)

#: A research thread's tools (`mcp.research_tools`): read a project's source at a
#: commit, record candidates and claims, and queue a pick for review. Granted
#: only to research threads (`services.baxter_chat_research`).
RESEARCH_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.RESEARCH_REPO,
    McpTool.RESEARCH_RECORD,
    McpTool.SURVEY_QUEUE,
    McpTool.FETCH_REFERENCE,
)

#: Booking docker capacity. Folded into `STAGE_DEFAULT_MCP_TOOLS`, which
#: reverses the first cut of this feature and is worth explaining, because the
#: original argument was not wrong — it was incomplete.
#:
#: That argument was: a tool an agent is offered is a tool it will find a reason
#: to call, and most stages never start a container. True. What it missed is
#: that the shared prompt asset documents this protocol to *every* agent
#: unconditionally, so withholding the tools did not stop agents reaching for
#: them — it produced the precise failure `mcp_context.resolve_control_plane_transport`
#: was written to prevent: a prompt telling an agent to call tools it does not
#: have. Between a granted tool that is rarely needed and a documented tool that
#: cannot be called, only the second is a defect.
#:
#: The cost of granting is genuinely small: all four are auto-approved, so none
#: reaches the inbox; a spurious reserve books capacity the reaper hands back;
#: and the ledger is advisory, so an unused grant changes nothing. The cost of
#: withholding is an agent that needs capacity, is told how to ask for it, and
#: cannot.
#:
#: A stage that declares a `docker_footprint` does not need these — the
#: orchestrator takes its lease around the whole run
#: (`services/stages/stage_docker_capacity.py`), so capacity is held before the agent's
#: first turn. These cover the ad-hoc case: a stack started outside a stage that
#: declared one.
DOCKER_CAPACITY_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.RESERVE_DOCKER_CAPACITY,
    McpTool.RENEW_DOCKER_LEASE,
    McpTool.RELEASE_DOCKER_CAPACITY,
    McpTool.DOCKER_CAPACITY_STATUS,
)

#: Local instances: a branch server or dev client on a free port, launched from
#: the templates in `services/local_instances.py` (the tools themselves are
#: lore-eden's, adapted in `mcp/local_instance_tools.py`).
#:
#: Offered to every stage, like docker capacity, for the same reason: a verify
#: or visual_qa stage that could exercise the change it reviews, and is told
#: how, but cannot, is the worst of both. A stage that does not need them
#: simply does not call them.
LOCAL_INSTANCE_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.LIST_INSTANCES,
    McpTool.LAUNCH_INSTANCE,
    McpTool.INSTANCE_STATUS,
    McpTool.RESTART_INSTANCE,
    McpTool.STOP_INSTANCE,
)

STAGE_DEFAULT_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.GET_TICKET,
    McpTool.LIST_TICKETS,
    McpTool.ATTACH_ARTIFACT,
    # The documents its ancestors carry — the architecture and decisions an
    # initiative or milestone was planned with — are part of a stage's brief.
    McpTool.LIST_ARTIFACTS,
    McpTool.READ_ARTIFACT,
    # A stage that must produce evidence needs the tool to record it, or it is
    # blocked with no way to comply.
    McpTool.ATTACH_EVIDENCE,
    # The PR's user-facing surfaces section is assembled from these answers;
    # whichever stage settles them (ui-design, or the implementer that built the
    # surface) needs to be able to record them.
    McpTool.RECORD_UX_ANSWERS,
    # The visual review lane cannot pass without a conforming record, so every
    # stage that can run that lane needs the tool that writes one.
    McpTool.RECORD_VISUAL_QA_RESULT,
    # Declares the files a run is about to change, for its siblings' prompts.
    McpTool.CLAIM_PATHS,
    # A bug ticket's spec stage cannot pass without its fix coverage record.
    McpTool.RECORD_FIX_COVERAGE,
    # Friction is filed DURING a run, by whichever stage met it, without
    # creating a ticket — so every stage is offered it or "during any run" is
    # not what the tool does.
    McpTool.RECORD_FRICTION,
    # Its correctness twin, for the same reason: a defect in work the pipeline
    # already completed is found by whichever stage trips over it, which is
    # rarely the stage that completed it.
    McpTool.RECORD_WRONG_RESULT,
    # A question the stage would otherwise have buried in a checkpoint: filed
    # in the inbox with the default it carries on with (`operator_questions`).
    McpTool.ASK_OPERATOR,
    McpTool.LIST_OPERATOR_QUESTIONS,
    # Any stage may find something it believes without proof; recording it is
    # the normal path, so every stage can, and every stage can read the class.
    McpTool.RECORD_ASSERTED_NOT_PROVEN,
    McpTool.OPEN_CLAIMS,
    # The spec stage's scope round decides the findings filed against its
    # ticket. Offered to every stage like the fix coverage record; the handler
    # refuses any run but the source ticket's own spec (`mcp.discovery_tools`).
    McpTool.DECIDE_FINDING,
    # Any stage that may file a finding may find it already filed: the filing
    # check refuses a repeat and names this as the way to record it.
    McpTool.RECORD_OCCURRENCE,
    # The verify stage settles each criterion met; the spec delegates. Offered
    # to every stage; the handler admits only that stage on its own ticket
    # (`mcp.criterion_tools`), so no implementer grades its own work.
    McpTool.SETTLE_CRITERION,
    McpTool.REQUEST_APPROVAL,
    # Stage work reads library documentation. Offering the cache means the raw
    # HTML is paid for once per URL rather than once per run, and a stage that
    # is not offered it reaches for WebFetch instead.
    McpTool.FETCH_REFERENCE,
    # Offered beside it, because the pair is a two-step flow: search finds the
    # exact page, fetch reads it. A stage given only the fetcher guesses URLs.
    McpTool.SEARCH_REFERENCE,
    # A survey pass runs as a stage of its carrier ticket and records everything
    # through these; any stage reading a reference source may cite it the same way.
    *SURVEY_MCP_TOOLS,
    # Docker capacity, offered to every stage — see DOCKER_CAPACITY_MCP_TOOLS
    # below for why this reverses the first cut.
    *DOCKER_CAPACITY_MCP_TOOLS,
    *LOCAL_INSTANCE_MCP_TOOLS,
    # A fact or a reason an earlier stage on the ticket already has, asked of
    # its session instead of re-derived. Offered to every stage; the handler
    # refuses a judging one (`services.stages.stage_ask`).
    McpTool.ASK_EARLIER_STAGE,
    # What the shared UI library already provides, asked rather than injected.
    # The inventory is never rendered into a prompt, so this grant is the only
    # thing that tells an agent the catalog can be asked at all.
    McpTool.LIST_BLOCKS,
    # The first hop to a file, and the run's budget of whole ones.
    McpTool.FIND_CODE,
)

MEMORY_DEFAULT_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.MEMORY_STATUS,
    McpTool.SEARCH_MEMORY,
    McpTool.APPEND_LEARNING,
    McpTool.UPSERT_MEMORY,
    McpTool.UPSERT_BLOG_POST,
    McpTool.CREATE_MEMORY_RELATION,
)

#: The initiative planner: read the plan and the tickets behind it, file a
#: schedule proposal, drive the work, and grow the initiative when the operator
#: asks it to. Dates stay proposals; scope does not, because the operator asking
#: in the initiative's own chat is the request (the same footing a Baxter
#: chat's ticket plan is created on). Without these the planner could only tell the operator
#: to go and cut the tickets somewhere else.
INITIATIVE_PLANNER_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.GET_INITIATIVE_PLAN,
    McpTool.PROPOSE_INITIATIVE_SCHEDULE,
    # Expanding the initiative: a milestone under it, work under a milestone,
    # an existing ticket widened or tracked, and the order between them.
    McpTool.CREATE_TICKET,
    McpTool.UPDATE_TICKET,
    McpTool.ADD_INITIATIVE_MEMBER,
    McpTool.LINK_DEPENDENCY,
    # Driving the plan: these start real agent runs, so on a stage run they go
    # to the inbox like any dispatch; marking a ticket as needing a person only
    # ever stops work, so it does not.
    McpTool.SET_INITIATIVE_AUTOPILOT,
    McpTool.START_INITIATIVE_WORK,
    McpTool.MARK_NEEDS_PERSON,
    McpTool.GET_TICKET,
    McpTool.GET_TICKET_BY_EXTERNAL,
    McpTool.LIST_TICKETS,
)

# --- Permission-bridge policy (auto-approve vs inbox vs hard deny) ------------

READ_ONLY_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {
        McpTool.GET_TICKET,
        McpTool.GET_TICKET_BY_EXTERNAL,
        McpTool.LIST_TICKETS,
        McpTool.LIST_ARTIFACTS,
        McpTool.READ_ARTIFACT,
        McpTool.MEMORY_STATUS,
        McpTool.SEARCH_MEMORY,
        McpTool.DOCTOR,
        # Names and sizes from the disk scan; `rescan` walks metadata only.
        McpTool.DISK_USAGE,
        # Counts over approvals and state-change events; writes nothing.
        McpTool.INTERVENTION_METRIC,
        # The branch-move ledger's rows; nothing on disk or in git is touched.
        McpTool.BRANCH_MOVES,
        # The per-command push footprints a workspace's hooks read.
        McpTool.PUSH_FOOTPRINTS,
        # The chain and the live marks; a credential-source probe, no values.
        McpTool.FALLBACK_CHAIN,
        McpTool.DOCKER_CAPACITY_STATUS,
        # The queue's rows, plus one GitHub read of a testing entry's checks.
        McpTool.MERGE_QUEUE_STATUS,
        McpTool.GET_INITIATIVE_PLAN,
        McpTool.LIST_INSTANCES,
        McpTool.LIST_UI_ACTIONS,
        McpTool.LIST_OPERATOR_QUESTIONS,
        # Also stamps `ready_at` the first time an instance answers — the
        # registry's own bookkeeping, not a change to anything it describes.
        McpTool.INSTANCE_STATUS,
    }
)

# Bookkeeping writes that land only in Loregarden's own stores — the Obsidian
# vault, the memory graph, and the artifacts table. They cannot touch the repo,
# the filesystem outside the vault, or workflow state, so gating them behind a
# human click buys no safety: it just spends the run's timeout budget.
#
# Deliberately excluded — these mutate workflow state or write repo files, and
# stay gated on stage runs: complete_stage, skip_stage, block_ticket,
# update_ticket, write_handoff, request_approval, start/complete_orchestration,
# start_stage.
CONTROL_PLANE_WRITE_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {
        McpTool.APPEND_CHECKPOINT,
        # Files a *pending* proposal only; a person accepting it is the write.
        McpTool.PROPOSE_INITIATIVE_SCHEDULE,
        # Same: chat feature-loop criteria are drafts until the operator accepts them.
        McpTool.PROPOSE_FEATURE_CRITERIA,
        # Same: a chat's ticket plan is a draft until the operator presses Create.
        McpTool.PROPOSE_TICKET_PLAN,
        # A tag that keeps the autopilot away from a ticket; it starts nothing.
        McpTool.MARK_NEEDS_PERSON,
        McpTool.APPEND_LEARNING,
        McpTool.UPSERT_MEMORY,
        McpTool.CREATE_MEMORY_RELATION,
        McpTool.UPSERT_BLOG_POST,
        McpTool.ATTACH_ARTIFACT,
        McpTool.RECORD_UX_ANSWERS,
        McpTool.RECORD_VISUAL_QA_RESULT,
        McpTool.RECORD_FIX_COVERAGE,
        # Observes a loop and writes no workflow state; an unattended run
        # that had to wait on a click to file one would spend its timeout
        # on the record of why it was stuck.
        McpTool.RECORD_FRICTION,
        # The same: evidence about finished work, and it moves no ticket by
        # construction. Every filing waiting on a human click would spend an
        # unattended run's timeout on the record of what went wrong.
        McpTool.RECORD_WRONG_RESULT,
        # Reads the index and the run's own checkout, and records what that cost.
        McpTool.FIND_CODE,
        # A warning to siblings about the run's own ticket; it moves nothing.
        McpTool.CLAIM_PATHS,
        # Files an inbox card, or the decision block a stage would raise anyway;
        # gating the question behind a click would ask whether it may ask.
        McpTool.ASK_OPERATOR,
        # Answers an inbox item, but only with the operator's own words, which the
        # handler finds in their chat or labels as given outside it. Gating it
        # would ask the operator to approve passing on what they just said.
        McpTool.RELAY_OPERATOR_ANSWER,
        # Filing what we believe without proof must be cheaper than staying
        # quiet about it: an approval card on the record is how the class stays
        # empty. Reading it is a read.
        McpTool.RECORD_ASSERTED_NOT_PROVEN,
        McpTool.OPEN_CLAIMS,
        # A scope round runs unattended, so an inbox card per finding would
        # stall it. The handler admits only the finding's own spec run, and
        # every decision carries a reason on the record.
        McpTool.DECIDE_FINDING,
        # A sighting of a defect already filed adds evidence and priority to an
        # open ticket; it is the unattended path the filing refusal names.
        McpTool.RECORD_OCCURRENCE,
        # Verify settles criteria unattended; the handler admits only the
        # disposition's own stage on its own ticket, and each carries a reason.
        McpTool.SETTLE_CRITERION,
        McpTool.WRITE_DOCUMENT,
        McpTool.ATTACH_EVIDENCE,
        McpTool.SEARCH_PRIOR_WORK,
        # The survey drains unattended by decision (2026-10-21): its ticket writes
        # are read back byte-exact, and the one human gate (admitting a source) is
        # an inbox card the service files itself.
        *SURVEY_MCP_TOOLS,
        # Writes only the research record (questions, candidates, claims); the
        # service refuses a verified claim it cannot check, so a click adds nothing.
        McpTool.RESEARCH_RECORD,
    }
)

#: Reserve, renew and release on the docker capacity ledger. Auto-approved, and
#: held beside `CONTROL_PLANE_WRITE_MCP_TOOLS` rather than folded into it for the
#: same reason `NETWORK_EGRESS_MCP_TOOLS` is: that set promises its members
#: cannot touch workflow state, and a scheduler ledger that decides whether
#: another run may start is workflow state by any honest reading.
#:
#: Auto-approved anyway, and the argument is concrete. An agent that has to wait
#: for a human click to *release* a lease will simply not release it, and
#: capacity leaks until the reaper notices — so gating the release makes the
#: ledger less accurate, not safer. A gated *reserve* is worse still: it turns a
#: two-second wait into a wait bounded by how long somebody takes to look at an
#: inbox, spent out of the run's own timeout budget. And every one of the three
#: is undone by the reaper, which is what makes auto-approval cheap here.
#:
#: `FORCE_RELEASE_DOCKER_LEASE` is deliberately NOT in this set: it takes
#: capacity away from something that may still be running, which is the one
#: action here that can hurt a peer. Nor is `PRIORITIZE_CAPACITY_LEASE`: it
#: puts one claim ahead of every other waiter, so an agent asking for it goes
#: to the approval inbox rather than jumping the line on its own say-so.
CAPACITY_LEASE_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {
        McpTool.RESERVE_DOCKER_CAPACITY,
        McpTool.RENEW_DOCKER_LEASE,
        McpTool.RELEASE_DOCKER_CAPACITY,
    }
)


#: Launch and stop on local instances. Auto-approved, and in a set of their own
#: because neither fits the promises the sets above make: launch starts a
#: process, stop ends one.
#:
#: The argument mirrors `CAPACITY_LEASE_MCP_TOOLS`. Launch can only run the
#: host's templates — no command reaches the tool — and a branch server boots
#: sandboxed on a database snapshot, so the worst an agent can start is a copy
#: of this control plane on a spare port. Gating *stop* would leak: an agent
#: that must wait on a human to clean up will not, and the instance holds its
#: port and its snapshot until someone notices. Stop cannot reach main, which
#: registered itself; the manager refuses with `not_managed`. Restart is a stop
#: and a launch of the same command, so both arguments cover it: it reaches
#: only instances the launcher started, and runs only what a template built.
LOCAL_INSTANCE_WRITE_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {McpTool.LAUNCH_INSTANCE, McpTool.RESTART_INSTANCE, McpTool.STOP_INSTANCE}
)


#: Tools that reach the network. Auto-approved, but kept out of the two sets
#: above rather than folded into them: `CONTROL_PLANE_WRITE_MCP_TOOLS` promises
#: its members "cannot touch the repo, the filesystem outside the vault, or
#: workflow state", and a tool that makes an outbound request is a different
#: claim. The reason to auto-approve is the same one WebFetch is auto-approved
#: for in `agents/executors/tool_auto_approve.py`: the persisted allowlist keys
#: on the exact `tool_input`, so a per-URL prompt is a prompt on every distinct
#: URL — an approval nobody can meaningfully grant in advance, spending the
#: run's timeout budget to no benefit. Egress itself is bounded elsewhere: the
#: SSRF guard rejects non-global addresses on every hop, and the body is capped.
NETWORK_EGRESS_MCP_TOOLS: frozenset[McpTool] = frozenset(
    # research_repo clones a public repository into the reference cache and reads it.
    {McpTool.FETCH_REFERENCE, McpTool.SEARCH_REFERENCE, McpTool.RESEARCH_REPO}
)

#: A wait row for a child the chat turn already spawned. Auto-approved because
#: an inbox click would expire the originating turn; denied to orchestrated
#: pipeline agents the same way triage ops are.
CHAT_WAIT_MCP_TOOLS: frozenset[McpTool] = frozenset({McpTool.REGISTER_CHAT_WAIT})

#: What a chat turn says its work belongs to, so the commit it publishes names
#: the ticket. Auto-approved for the same reason the wait is: the declaration is
#: made mid-turn, and an inbox click would expire the turn that has to publish it.
CHAT_DECLARATION_MCP_TOOLS: frozenset[McpTool] = frozenset({McpTool.DECLARE_TURN_TICKET})

#: An image a chat turn shows the operator, copied into its thread's capture
#: store. Auto-approved for the same reason as the two above: the picture is
#: the turn's answer, and an inbox click would expire the turn that shows it.
#: It writes only inside that store, and only a file that sniffs as an image.
CHAT_CAPTURE_MCP_TOOLS: frozenset[McpTool] = frozenset({McpTool.ATTACH_CHAT_IMAGE})

#: Asking an earlier stage one question. Auto-approved, in a set of its own
#: because it spends money: it runs a model turn, which no set above does. What
#: that turn can do is fixed by the handler, not the caller: Read/Glob/Grep in
#: the earlier run's directory, no MCP, a forked session, a dollar budget and a
#: timeout, and at most `stage_ask.MAX_ASKS_PER_RUN` per asking run. Gating it
#: would put a click between a stage and an answer it asked for in order to
#: save time, paid out of that stage's own timeout.
STAGE_ASK_MCP_TOOLS: frozenset[McpTool] = frozenset({McpTool.ASK_EARLIER_STAGE})

#: Bringing a tree's integration branch up to its base. Auto-approved, in a set
#: of its own because it moves a ref, which no set above promises not to do.
#: Every move it makes is one the next dispatch into the tree makes unasked
#: (`target_branch.refresh_from_tips`): a clean merge, or a reset to the base
#: when the base already holds every change on the branch. Both go through
#: `integration_branch_moves.mover` (compare-and-swap, landing guard, ledger
#: row), and a branch with work the base lacks is never reset. A real conflict
#: goes to the merge turn under the switch and per-tip budget the health sweep
#: already obeys. Gating it would file an approval in order to clear one: the
#: tool exists so triage can clear a "Merge conflict:" card without a person.
INTEGRATION_REPAIR_MCP_TOOLS: frozenset[McpTool] = frozenset({McpTool.REPAIR_INTEGRATION_BRANCH})

AUTO_APPROVED_MCP_TOOLS: frozenset[McpTool] = (
    READ_ONLY_MCP_TOOLS
    | CONTROL_PLANE_WRITE_MCP_TOOLS
    | NETWORK_EGRESS_MCP_TOOLS
    | CAPACITY_LEASE_MCP_TOOLS
    | LOCAL_INSTANCE_WRITE_MCP_TOOLS
    | CHAT_WAIT_MCP_TOOLS
    | CHAT_DECLARATION_MCP_TOOLS
    | CHAT_CAPTURE_MCP_TOOLS
    | STAGE_ASK_MCP_TOOLS
    | INTEGRATION_REPAIR_MCP_TOOLS
)

#: Tools whose safety depends on *which* action was asked for, not just the tool
#: name. `check_organization` reads a workspace for one action and rewrites that
#: workspace's git hooks for another; auto-approving the name would auto-approve
#: the write. `argument_gated_auto_approval` decides per call.
#: `invoke_ui_action` is gated by the invoked action's catalog effect: a view
#: change auto-approves, a write is gated like any write tool.
ARGUMENT_GATED_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {McpTool.CHECK_ORGANIZATION, McpTool.INVOKE_UI_ACTION}
)

#: The operator moves triage can make on a work item: where it lives, how it
#: runs, and whether it should exist at all. Offered to the ticket rail and the
#: studio; never to a pipeline stage, which has no business rehoming the ticket
#: it was dispatched for.
TRIAGE_OPS_MCP_TOOLS: tuple[McpTool, ...] = (
    McpTool.MOVE_TICKET_WORKSPACE,
    McpTool.SET_TICKET_WORKFLOW,
    McpTool.REQUEUE_TICKET,
    McpTool.PIN_STAGE_AGENT,
    McpTool.LAND_TICKET,
    # Records the base commit that delivered a ticket closed as already shipped
    # under another ticket: triage's own reading, which no stage makes about the
    # ticket it runs (`services.delivery_record`).
    McpTool.RECORD_DELIVERY,
    # Repairs the tree's integration branch: the move a "Merge conflict:" card
    # asks for, when the base already holds the work or the merge is clean.
    McpTool.REPAIR_INTEGRATION_BRANCH,
    # Squash-merges the ticket's PR once GitHub says it can merge, then removes
    # its branch. Gated like any write (not auto-approved), and never a pipeline
    # stage's to call on the ticket it runs.
    McpTool.MERGE_PULL_REQUEST,
    # The merge queue (lg-milestone-that-971): status reads; enqueue and
    # dequeue are writes, gated like any write. Granting unattended landing
    # without also pre-resolving every other permission is 494's to carry;
    # these stay out of every auto-approved set until it does.
    McpTool.MERGE_QUEUE_STATUS,
    McpTool.ENQUEUE_MERGE,
    McpTool.DEQUEUE_MERGE,
    McpTool.SUPERSEDE_TICKET,
    # Publishes to, and pulls from, a GitHub repository: an operator move on a
    # ticket, never something a stage does to the ticket it was dispatched for.
    McpTool.SYNC_GITHUB_ISSUES,
)

#: Tools an orchestrated pipeline agent may not call. Interactive chat is exempt.
#:
#: WHAT THIS IS: a GUARDRAIL against a confused or looping agent, decided in
#: lg-workflow-integrity-584. It is NOT a security boundary, and grading a way
#: around it as Critical mistakes what it was built to do.
#:
#: WHY IT CANNOT BE A BOUNDARY. `orchestrated` comes from the
#: `X-Loregarden-Orchestrated` header the agent's own `--mcp-config` carries
#: (`agents/mcp_context.py`), so an agent with a shell can send the same request
#: without it. Authentication does not fix that: the agent MUST be able to reach
#: `/mcp` to do its job, so any credential it holds is one it can reuse. Today
#: the config carries no token at all, which means setting `LOREGARDEN_API_TOKEN`
#: would break every agent's MCP tools rather than protect them — it is
#: all-or-nothing, not a gradient.
#:
#: The one change that WOULD make this a boundary is deriving `orchestrated`
#: from the run rather than the request. That touches every tool's dispatch and
#: is deliberately not done here; see 584 for the conditions under which it is
#: worth revisiting.
#:
#: So: this stops an agent that wanders into the wrong tool. It does not stop one
#: that decides to route around it, and it is not trying to.
ORCHESTRATED_DENIED_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {
        #: Force-releasing takes docker capacity away from something that may
        #: still be running. An agent that finds the pool full has a legitimate
        #: reason to want this and no way to know whose work it would break.
        McpTool.FORCE_RELEASE_DOCKER_LEASE,
        # A stage is not talking to the operator, and answering the inbox from
        # inside one would let it sign off its own gate (`services.operator_relay`).
        McpTool.RELAY_OPERATOR_ANSWER,
        # CREATE_TICKET was here (a9-create-ticket-mcp-tool) while the review
        # contract told reviewers to file findings with it. Denied the tool, a
        # reviewer filed lg-milestone-that-1315 by curling the REST API instead,
        # unattributed. It is allowed again, attributed and capped per run, in
        # `services.agent_ticket_filing`.
        # An agent this control plane dispatched is *inside* a stage; checking
        # another one out to an outside harness from there would fork the
        # pipeline it is running.
        McpTool.BEGIN_EXTERNAL_STAGE,
        McpTool.FINISH_EXTERNAL_STAGE,
        # Same reasoning as BEGIN_EXTERNAL_STAGE, and the position 584 AC5 asked
        # for: an agent inside a stage starting an orchestration forks the
        # pipeline it is running. Nothing legitimate breaks — the control plane
        # starts child orchestrations itself through `subtree_auto_run`, not
        # through this tool.
        #
        # BLOCK_TICKET is deliberately NOT here, which is the other half of that
        # position. It is the sanctioned way for an agent to stop when it is
        # genuinely stuck, and denying it would push agents to invent worse
        # signals. The bypass it used to enable — block, restart, wipe the
        # counter — was closed in 560 by narrowing `clear_budget` to
        # `budget_reset_pending` alone.
        McpTool.START_ORCHESTRATION,
        #: None of them may rehome, re-route or retire the ticket they run.
        *TRIAGE_OPS_MCP_TOOLS,
        # Chat-only: a pipeline stage has no wait table to write, and granting
        # it here would be the TRIAGE_OPS pattern inverted.
        McpTool.REGISTER_CHAT_WAIT,
        # Chat-only for the same reason: a stage publishes under its ticket's
        # own subject, which already carries the trailer.
        McpTool.DECLARE_TURN_TICKET,
        # Chat-only: a stage shows its screenshots as evidence on its ticket
        # (`loregarden_attach_evidence`), where its review reads them.
        McpTool.ATTACH_CHAT_IMAGE,
        # Chat-only: a plan is reviewed in the chat it was proposed in, and a
        # stage has no chat to show it in.
        McpTool.PROPOSE_TICKET_PLAN,
        # The stored steps run in the server's own process, with its network and
        # none of a stage's sandbox, in every later tree of the workspace. An agent
        # setting them would run what it liked outside the sandbox it is in.
        McpTool.SET_WORKTREE_SETUP,
    }
)

#: Arguments an orchestrated pipeline agent may not set, keyed by tool.
#:
#: `start_stage` itself stays available — a stage agent starting the next stage
#: is ordinary pipeline work. Its `force` argument is not: it clears the stage
#: retry budget's refusal, which is the circuit breaker that exists to stop the
#: very agent making the call from redispatching its own stage forever. Denying
#: the whole tool would break the pipeline; denying the argument closes the loop.
#:
#: Enforced in `mcp.tools.execute_tool`, not only in the permission bridge: the
#: bridge blanket-approves every non-denied tool on an `auto_approve` run and
#: writes no `approvals` row while doing it, and a direct `/mcp` POST never
#: reaches the bridge at all.
ORCHESTRATED_DENIED_MCP_ARGUMENTS: dict[McpTool, frozenset[str]] = {
    # `ignore_prerequisites` starts a ticket past the prerequisites holding it:
    # a person's call, never the call of an agent inside the stage it would start.
    McpTool.START_STAGE: frozenset({"force", "ignore_prerequisites"}),
    # `create_github` creates a repository on GitHub under a named account and
    # pushes to it: an outward, irreversible action a person authorizes, from
    # the CLI or a chat turn. The local bootstrap stays available to a stage
    # run, so a ticket can still make its own repository.
    McpTool.BOOTSTRAP_WORKSPACE: frozenset({"create_github"}),
    # `discard_uncommitted` destroys work that exists in one checkout and
    # nowhere else. The tool itself stays available — an agent clearing its own
    # closed ticket's clean checkout is what it is for — and only the argument
    # that drops the work-losing premises is a person's call.
    McpTool.RELEASE_TICKET_CHECKOUT: frozenset({"discard_uncommitted"}),
    # `foreign_attested` IS the per-document human attestation AC6 requires
    # (lg-code-knowledge-1189): a person saying this prose derives from no file
    # in this repository, which no check can tell apart from a file this
    # repository deleted. An agent that may set it attests to its own
    # documents, and the body the read path withholds from it unlocks on the
    # next turn. The tool itself stays available — re-anchoring a drifted
    # all-local document is ordinary agent work, and the gate's own refusal
    # text points agents at it — and only the attestation is a person's call.
    McpTool.REANCHOR_DOCUMENT: frozenset({"foreign_attested"}),
}

#: Why each tool's arguments above are denied, in the words the refused caller
#: reads. One entry per tool in `ORCHESTRATED_DENIED_MCP_ARGUMENTS`: the reason
#: is the whole value of the refusal, and a shared one was wrong for both.
ORCHESTRATED_DENIAL_REASONS: dict[McpTool, str] = {
    McpTool.START_STAGE: "it would clear the circuit breaker that stopped this stage. "
    "Ask a human to force it.",
    McpTool.BOOTSTRAP_WORKSPACE: "creating a repository on GitHub is an outward action a "
    "person authorizes, not an orchestrated run. Bootstrap the local repository without it, "
    "and end `blocked` with a `decision` whose option is the "
    "`loregarden-cli.sh mcp call loregarden_bootstrap_workspace … create_github=true` command.",
    McpTool.RELEASE_TICKET_CHECKOUT: "it destroys work that exists in this checkout and "
    "nowhere else, which is a person's call and not an orchestrated run's. Call the tool "
    "without the argument to clear a checkout that holds nothing, and end `blocked` with a "
    "`decision` whose option is the `loregarden-cli.sh mcp call "
    "loregarden_release_ticket_checkout ticket_id=<id> discard_uncommitted=true` command.",
    McpTool.REANCHOR_DOCUMENT: "it is the per-document attestation that a human derived "
    "this prose from no file tracked here, which is a person's call and not an orchestrated "
    "run's. Call the tool without the argument to re-anchor what does resolve locally, and "
    "end `blocked` with a `decision` whose option is the `loregarden-cli.sh mcp call "
    "loregarden_reanchor_document artifact_id=<id> foreign_attested=true` command.",
}


# Ticket-scoped chat enrichment: fill ticket_id when the open work item is known.
TICKET_SCOPED_MCP_TOOLS: frozenset[McpTool] = frozenset(
    {
        McpTool.UPDATE_TICKET,
        McpTool.BLOCK_TICKET,
        McpTool.REPAIR_INTEGRATION_BRANCH,
        McpTool.ATTACH_ARTIFACT,
        McpTool.RECORD_UX_ANSWERS,
        McpTool.RECORD_VISUAL_QA_RESULT,
        McpTool.RECORD_FIX_COVERAGE,
        McpTool.RECORD_FRICTION,
        McpTool.RECORD_WRONG_RESULT,
        McpTool.ASK_OPERATOR,
        McpTool.LIST_OPERATOR_QUESTIONS,
        McpTool.RECORD_ASSERTED_NOT_PROVEN,
        McpTool.ATTACH_EVIDENCE,
        McpTool.APPEND_CHECKPOINT,
        McpTool.APPEND_LEARNING,
        McpTool.WRITE_HANDOFF,
        McpTool.REQUEST_APPROVAL,
        McpTool.START_ORCHESTRATION,
        McpTool.START_STAGE,
        McpTool.COMPLETE_STAGE,
        McpTool.SKIP_STAGE,
        McpTool.COMPLETE_ORCHESTRATION,
        McpTool.SEARCH_PRIOR_WORK,
        *TRIAGE_OPS_MCP_TOOLS,
    }
)
