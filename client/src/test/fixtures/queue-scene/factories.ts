import type { Approval } from "../../../api/chatTypes";
import type { DiskOverview } from "../../../api/diskTypes";
import type {
  CapacityPoolSummary,
  HostCapacitySummary,
  CapacityShortfall,
  DockerCapacityStatus,
  DockerLeaseRow,
} from "../../../api/dockerTypes";
import type {
  MergeQueueEntry,
  MergeQueueOverview,
  MergeQueueView,
} from "../../../api/mergeQueueApi";
import type { WaitingBoard, WaitingRow } from "../../../api/waitingApi";
import type {
  ActiveRun,
  LaneAttentionEntry,
  LaneEntry,
  QueueLane,
} from "../../../lib/queueSocket";
import type {
  DrawableQueue,
  QueueScene,
  QueueSceneReads,
  SourceRead,
  WorkspaceWaitingBoardRead,
} from "../../../lib/queueScene/types";
import recordedMergeOverview from "../prod-shape/merge-queue-overview.json";

/** Pinned epoch ms used across deterministic queueScene tests: 2026-12-23T12:00:00Z. */
export const FIXED_NOW = Date.parse("2026-12-23T12:00:00Z");

export function isoSecondsAgo(secondsAgo: number, now = FIXED_NOW): string {
  return new Date(now - secondsAgo * 1000).toISOString();
}

export function sourceRead<T>(
  data: T | undefined,
  readAt: number | null = FIXED_NOW - 5_000,
  error: string | null = null,
): SourceRead<T> {
  return { data, readAt, error };
}

export function makeActiveRun(overrides: Partial<ActiveRun> = {}): ActiveRun {
  return {
    run_id: "run-1",
    ticket_id: "t-1",
    ticket_code: "lg-hive-1",
    ticket_title: "Sample ticket",
    slot_number: 1,
    elapsed_seconds: 120,
    status: "running",
    agent_id: "frontend_implementer",
    // The feed orders the floor by assignment, and liveness reads last_seen_at
    // (lg-hive-workplace-900): both are required, so the fixture pins them.
    assigned_at: isoSecondsAgo(120),
    last_seen_at: isoSecondsAgo(5),
    // Required and nullable for the same reason as the two above: a reader
    // tells a lane waiting for the machine from one whose driver is gone by
    // `capacity_wait !== null`, and an absent key is not a null
    // (lg-carry-product-3560). Not in a capacity line is the usual state.
    capacity_wait: null,
    ...overrides,
  };
}

export function makeLaneEntry(overrides: Partial<LaneEntry> = {}): LaneEntry {
  return {
    entry_id: "entry-1",
    ticket_id: "t-2",
    ticket_code: "lg-hive-2",
    ticket_title: "Waiting ticket",
    workspace_id: "ws-1",
    slot_number: 1,
    position: 1,
    auto_approve: true,
    stop_at_stage_key: "",
    queued_at: isoSecondsAgo(60),
    wait_seconds: 60,
    ...overrides,
  };
}

export function makeLaneAttention(
  overrides: Partial<LaneAttentionEntry> = {},
): LaneAttentionEntry {
  return {
    entry_id: "attn-1",
    ticket_id: "t-attn-1",
    ticket_external_id: "lg-hive-99",
    ticket_title: "Blocked ticket",
    ticket_state: "blocked",
    workspace_id: "ws-1",
    workspace_slug: "loregarden",
    workspace_name: "Loregarden",
    slot_number: 1,
    outcome: "blocked",
    stopped_count: 1,
    run_code: "run_attn_1",
    last_stage_key: "implement",
    failure_reason: "gate failed",
    retry_count: 0,
    started_at: isoSecondsAgo(600),
    finished_at: isoSecondsAgo(300),
    duration_seconds: 300,
    ...overrides,
  };
}

export function makeQueueLane(overrides: Partial<QueueLane> = {}): QueueLane {
  return {
    slot_number: 1,
    running: null,
    waiting: [],
    attention: [],
    attention_total: 0,
    ...overrides,
  };
}

export function makePoolSummary(
  overrides: Partial<CapacityPoolSummary> = {},
): CapacityPoolSummary {
  const ceiling = {
    cpus: 12,
    memory_mb: 24576,
    leases: 9,
    source: "probe" as const,
    probed_at: isoSecondsAgo(30),
    error: "",
    ...overrides.ceiling,
  };
  const in_use = {
    cpus: 2,
    memory_mb: 4096,
    leases: 1,
    ...overrides.in_use,
  };
  return {
    ceiling,
    in_use,
    external_cpus: overrides.external_cpus ?? 0,
    available: overrides.available ?? {
      cpus: Math.max(0, ceiling.cpus - in_use.cpus),
      memory_mb: Math.max(0, ceiling.memory_mb - in_use.memory_mb),
      leases: Math.max(0, ceiling.leases - in_use.leases),
    },
    available_after_load: overrides.available_after_load ?? {
      cpus: Math.max(0, ceiling.cpus - in_use.cpus - (overrides.external_cpus ?? 0)),
    },
  };
}

export function makeHostSummary(
  overrides: Partial<HostCapacitySummary> = {},
): HostCapacitySummary {
  return {
    ...makePoolSummary(overrides),
    memory: overrides.memory ?? { total_mb: 32768, used_mb: 16384, swap_used_mb: 0, error: "" },
  };
}

export function makeLeaseRow(
  overrides: Partial<DockerLeaseRow> = {},
): DockerLeaseRow {
  const status = overrides.status ?? "held";
  return {
    lease_id: "lease-1",
    status,
    holder_label: "pytest",
    holder: {
      what: "pytest",
      branch: "main",
      worktree: null,
      pid: 1234,
    },
    holder_kind: "command",
    pool: "host",
    parent_lease_id: null,
    covered_cpus: 0,
    covered_memory_mb: 0,
    agent_run_id: null,
    ticket_id: "t-1",
    footprint: "light",
    cpus: 2,
    memory_mb: 2048,
    compose_project: "",
    container_names: [],
    position: status === "waiting" ? 1 : null,
    priority_reason: null,
    prioritized_at: null,
    expires_at: isoSecondsAgo(-600),
    expires_in_seconds: 600,
    estimated_wait_seconds: null,
    estimated_wait_low_seconds: null,
    estimated_wait_high_seconds: null,
    estimate_basis: "unknown",
    poll_count: 1,
    requested_at: isoSecondsAgo(60),
    held_seconds: status === "held" ? 60 : null,
    expected_seconds: null,
    expected_from_history: false,
    over_expected_seconds: null,
    progress: null,
    activity: null,
    waiting_seconds: status === "waiting" ? 60 : null,
    last_seen_seconds_ago: status === "waiting" ? 5 : null,
    poll_stalled: false,
    drops_in_seconds: null,
    running_container_count: null,
    last_probe_outcome: "",
    last_probe_error: "",
    ...overrides,
  };
}

export function makeShortfall(
  overrides: Partial<CapacityShortfall> = {},
): CapacityShortfall {
  return {
    pool: "host",
    resource: "cpus",
    needed: 4,
    free: 2,
    outside_load: 0,
    ...overrides,
  };
}

export function makeCapacityStatus(
  overrides: Partial<DockerCapacityStatus> = {},
): DockerCapacityStatus {
  const dockerPool = makePoolSummary({
    ceiling: overrides.ceiling,
    in_use: overrides.in_use,
    external_cpus: overrides.external_cpus,
    available: overrides.available,
    available_after_load: overrides.available_after_load,
  });
  return {
    enabled: true,
    ...dockerPool,
    host: overrides.host ?? makeHostSummary(),
    head_shortfall: null,
    holders: [],
    waiting: [],
    orphaned: [],
    unverifiable: [],
    ...overrides,
  };
}

export function makeMergeEntry(
  overrides: Partial<MergeQueueEntry> = {},
): MergeQueueEntry {
  return {
    id: "mq-1",
    ticket_id: "t-mq-1",
    ticket_external_id: "lg-mq-1",
    ticket_title: "Merge ticket",
    position: 1,
    ahead: 0,
    state: "queued",
    wait: "",
    is_head: true,
    pr_number: 101,
    pr_url: "https://github.com/laazer/loregarden/pull/101",
    source_branch: "loregarden/lg-mq-1",
    head_sha: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    staged_sha: "",
    staged_tree: "",
    merge_commit: "",
    landed_tree: "",
    attempts: 1,
    stop_reason: "",
    next_step: "",
    detail: "",
    log_tail: "",
    conflicted_files: [],
    artifact_ref: "",
    can_withdraw: true,
    can_retry: false,
    enqueued_at: isoSecondsAgo(120),
    state_changed_at: isoSecondsAgo(120),
    ...overrides,
  };
}

export function makeMergeOverview(
  queues: MergeQueueView[] = [],
): MergeQueueOverview {
  return { queues };
}

/** Seeded from the recorded prod-shape fixture (spec R10). */
export function mergeQueueOverviewFixture(): MergeQueueOverview {
  return recordedMergeOverview as unknown as MergeQueueOverview;
}

export function makeWaitingRow(
  overrides: Partial<WaitingRow> = {},
): WaitingRow {
  return {
    key: "prereq:t-block-1",
    source: "prerequisite",
    ticket: {
      id: "t-block-1",
      external_id: "lg-block-1",
      title: "Blocker ticket",
    },
    text: "blocks 3 open tickets",
    held_count: 3,
    ...overrides,
  };
}

export function makeWaitingBoard(
  workspace = "loregarden",
  prerequisiteRows: WaitingRow[] = [],
  extraGroups: Partial<WaitingBoard["groups"]> = {},
): WaitingBoard {
  return {
    workspace,
    now: new Date(FIXED_NOW).toISOString(),
    dated: [],
    overdue: 0,
    groups: {
      you: extraGroups.you ?? [],
      ticket: [...prerequisiteRows, ...(extraGroups.ticket ?? [])],
      outside: extraGroups.outside ?? [],
    },
  };
}

export function makeApproval(overrides: Partial<Approval> = {}): Approval {
  return {
    id: "appr-1",
    title: "Approve stage",
    level: "stage",
    workspace_slug: "loregarden",
    stage_key: "review",
    stage_name: "Review",
    impact: "low",
    ticket_id: "t-appr-1",
    ticket_external_id: "lg-appr-1",
    kind: "workflow_gate",
    status: "pending",
    run_id: "run-1",
    tool_name: "",
    tool_input_json: "{}",
    cli_adapter: "claude",
    created_at: isoSecondsAgo(180),
    ...overrides,
  };
}

export function makeDiskOverview(
  usedBytes = 500 * 1024 ** 3,
  totalBytes = 1000 * 1024 ** 3,
): DiskOverview {
  return {
    volume: {
      path: "/",
      total_bytes: totalBytes,
      used_bytes: usedBytes,
      free_bytes: Math.max(0, totalBytes - usedBytes),
    },
    status: {
      state: "done",
      started_at: isoSecondsAgo(600),
      entries: 1000,
      current_root: "/",
      error: "",
    },
    scan: null,
    added_roots: [],
  };
}

export function makeHealthyEmptyReads(
  overrides: Partial<QueueSceneReads> = {},
): QueueSceneReads {
  const defaultDep: WorkspaceWaitingBoardRead = {
    workspaceSlug: "loregarden",
    ...sourceRead(makeWaitingBoard("loregarden", [])),
  };
  return {
    lanes: sourceRead([makeQueueLane({ slot_number: 1 })]),
    capacity: sourceRead(makeCapacityStatus()),
    merge: sourceRead(makeMergeOverview([{ workspace_slug: "loregarden", entries: [], head_id: null }])),
    dependencyWaits: [defaultDep],
    inbox: sourceRead([]),
    disk: sourceRead(makeDiskOverview()),
    ...overrides,
  };
}

export function findQueue(scene: QueueScene, id: string): DrawableQueue {
  const found = scene.queues.find((q) => q.id === id);
  if (!found) {
    throw new Error(`Expected queue "${id}" in [${scene.queues.map((q) => q.id).join(", ")}]`);
  }
  return found;
}

/** Universal link invariant (spec R2, R5, R10): every item has >= 1 link; 'none' is alone with non-empty reason. */
export function assertAllLinksValid(scene: QueueScene): void {
  for (const queue of scene.queues) {
    for (const item of queue.items) {
      expect(item.links.length).toBeGreaterThanOrEqual(1);
      const noneLinks = item.links.filter((l) => l.kind === "none");
      if (noneLinks.length > 0) {
        expect(item.links).toHaveLength(1);
        expect(noneLinks[0].kind).toBe("none");
        if (noneLinks[0].kind === "none") {
          expect(noneLinks[0].reason.trim().length).toBeGreaterThan(0);
        }
      }
    }
  }
}
