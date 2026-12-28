import type { Approval } from "../../../api/chatTypes";
import type { DockerLeaseRow } from "../../../api/dockerTypes";
import type { MergeQueueEntry } from "../../../api/mergeQueueApi";
import {
  assertAllLinksValid,
  findQueue,
  FIXED_NOW,
  isoSecondsAgo,
  makeActiveRun,
  makeApproval,
  makeCapacityStatus,
  makeHealthyEmptyReads,
  makeLaneAttention,
  makeLaneEntry,
  makeLeaseRow,
  makeMergeEntry,
  makeMergeOverview,
  makeQueueLane,
  makeShortfall,
  makeWaitingBoard,
  makeWaitingRow,
  mergeQueueOverviewFixture,
  sourceRead,
} from "../../../test/fixtures/queue-scene";
import { buildQueueScene } from "../buildQueueScene";

describe("buildQueueScene — per-source mapping (R5.1–R5.5)", () => {
  it("R5.1 Lanes: maps 0 lanes to one empty 'lanes' queue and maps run/entry/attention items & links", () => {
    const zeroLanes = buildQueueScene(makeHealthyEmptyReads({ lanes: sourceRead([]) }), FIXED_NOW);
    const emptyLanes = findQueue(zeroLanes, "lanes");
    expect(emptyLanes.state).toBe("empty");
    expect(emptyLanes.depth).toBe(0);
    expect(emptyLanes.held).toBe(0);

    const statusCases: Array<[string, string]> = [
      ["running", "running"],
      ["queued", "queued"],
      ["awaiting_permission", "blocked"],
      ["blocked", "blocked"],
      ["repairing", "blocked"],
      ["failed", "failed"],
      ["cancelled", "failed"],
      ["succeeded", "passed"],
      ["mystery_status", "unknown"],
    ];
    for (const [serverStatus, expectedState] of statusCases) {
      const scene = buildQueueScene(
        makeHealthyEmptyReads({
          lanes: sourceRead([
            makeQueueLane({
              slot_number: 2,
              running: makeActiveRun({ run_id: "r1", status: serverStatus, ticket_id: "t-run", ticket_code: "lg-1" }),
              waiting: [
                makeLaneEntry({ entry_id: "e2", position: 2, wait_seconds: undefined, queued_at: isoSecondsAgo(90), ticket_id: "" }),
                makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 201 * 60, ticket_id: "t-w1", ticket_code: "lg-2" }),
              ],
              attention: [makeLaneAttention({ entry_id: "a1", outcome: "failed" })],
            }),
          ]),
        }),
        FIXED_NOW,
      );
      const q = findQueue(scene, "lane:2");
      expect(q.depth).toBe(2);
      expect(q.held).toBe(1);
      expect(q.capacity).toBe(1);
      expect(q.items.map((i) => i.id)).toEqual([
        "lane:2:run:r1",
        "lane:2:entry:e1",
        "lane:2:entry:e2",
        "lane:2:attention:a1",
      ]);
      expect(q.items[0].state).toBe(expectedState);
      expect(q.items[1].state).toBe("overdue");
      expect(q.items[2].state).toBe("queued");
      expect(q.items[2].ageSeconds).toBe(90);
      expect(q.items[2].links).toEqual([{ kind: "none", reason: "no ticket id on the lane row" }]);
      expect(q.items[3].state).toBe("failed");
      expect(q.items[3].ageSeconds).toBeNull();
      expect(q.head).toEqual({ itemId: "lane:2:entry:e1", reason: "waiting for lane 2 (lg-1)" });
      assertAllLinksValid(scene);
    }

    const freeLane = buildQueueScene(
      makeHealthyEmptyReads({
        lanes: sourceRead([
          makeQueueLane({
            slot_number: 1,
            running: null,
            waiting: [makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 30 })],
          }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(freeLane, "lane:1").head?.reason).toBe("lane free; not started yet");
  });

  it("R5.2 Capacity: partitions by lease.pool, handles disabled ledger, global FIFO head reason, and unknown status", () => {
    const disabled = buildQueueScene(
      makeHealthyEmptyReads({ capacity: sourceRead(makeCapacityStatus({ enabled: false })) }),
      FIXED_NOW,
    );
    expect(findQueue(disabled, "capacity:host").state).toBe("unavailable");
    expect(findQueue(disabled, "capacity:host").unavailableReason).toBe("capacity ledger disabled");
    expect(findQueue(disabled, "capacity:docker").state).toBe("unavailable");
    expect(findQueue(disabled, "capacity:docker").unavailableReason).toBe("capacity ledger disabled");

    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(
          makeCapacityStatus({
            head_shortfall: [makeShortfall({ pool: "host", resource: "cpus", needed: 4, free: 2, outside_load: 3 })],
            holders: [
              makeLeaseRow({ lease_id: "h-host", pool: "host", status: "held", held_seconds: 300 * 60, ticket_id: "t-h1" }),
              makeLeaseRow({ lease_id: "h-doc", pool: "docker", status: "held", held_seconds: 60, ticket_id: null }),
            ],
            unverifiable: [{ lease_id: "h-doc", outcome: "error", error: "docker ps failed" }],
            waiting: [
              makeLeaseRow({ lease_id: "w-host", pool: "host", status: "waiting", position: 1, waiting_seconds: 120, priority_reason: "urgent" }),
              makeLeaseRow({ lease_id: "w-doc", pool: "docker", status: "waiting", position: 2, waiting_seconds: 60, poll_stalled: true }),
              makeLeaseRow({
                lease_id: "w-unk",
                pool: "host",
                status: "weird_status" as unknown as DockerLeaseRow["status"],
                position: 3,
                waiting_seconds: 30,
              }),
            ],
          }),
        ),
      }),
      FIXED_NOW,
    );

    const hostQ = findQueue(scene, "capacity:host");
    const dockerQ = findQueue(scene, "capacity:docker");
    expect(hostQ.depth).toBe(2);
    expect(hostQ.held).toBe(1);
    expect(dockerQ.depth).toBe(1);
    expect(dockerQ.held).toBe(1);
    expect(hostQ.head).toEqual({
      itemId: "lease:w-host",
      reason: "short of cpus in host pool: needs 4, 2 free",
    });
    expect(dockerQ.head).toEqual({
      itemId: "lease:w-doc",
      reason: "behind the line's head (pytest, host pool)",
    });
    expect(hostQ.items.find((i) => i.id === "lease:h-host")?.state).toBe("running"); // holders never overdue
    expect(hostQ.items.find((i) => i.id === "lease:w-host")?.state).toBe("expedited");
    expect(hostQ.items.find((i) => i.id === "lease:w-unk")?.state).toBe("unknown");
    expect(dockerQ.items.find((i) => i.id === "lease:h-doc")?.state).toBe("blocked"); // unverifiable
    expect(dockerQ.items.find((i) => i.id === "lease:w-doc")?.state).toBe("blocked"); // poll_stalled
    assertAllLinksValid(scene);
  });

  it("R5.3 & R10 Merge: recorded merge-queue-overview.json gives depth 2, held 1, 12 items, full, not retrying", () => {
    const fixtureNow = Date.parse("2026-09-28T00:10:00Z"); // 10 min after enqueued_at (< 56 min)
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        merge: sourceRead(mergeQueueOverviewFixture(), fixtureNow - 1000),
      }),
      fixtureNow,
    );
    const mq = findQueue(scene, "merge:loregarden");
    expect(mq.depth).toBe(2);
    expect(mq.held).toBe(1);
    expect(mq.items).toHaveLength(12); // withdrawn excluded
    expect(mq.state).toBe("full"); // held 1/1, attempts 1 (not retrying), head < 56m
    expect(mq.head?.reason).toBe("behind the entry in flight");
    assertAllLinksValid(scene);

    // Retrying when a live entry has attempts >= 2, and unknown state maps to 'unknown'
    const retryScene = buildQueueScene(
      makeHealthyEmptyReads({
        merge: sourceRead(
          makeMergeOverview([
            {
              workspace_slug: "loregarden",
              head_id: "mq-1",
              entries: [
                makeMergeEntry({ id: "mq-1", state: "testing", attempts: 2, ahead: 0 }),
                makeMergeEntry({
                  id: "mq-unk",
                  state: "alien_state" as unknown as MergeQueueEntry["state"],
                  ahead: 1,
                  pr_number: 0,
                  pr_url: "",
                  ticket_id: null,
                }),
              ],
            },
          ]),
        ),
      }),
      FIXED_NOW,
    );
    const retryQ = findQueue(retryScene, "merge:loregarden");
    expect(retryQ.state).toBe("retrying");
    const unkItem = retryQ.items.find((i) => i.id === "merge:mq-unk");
    expect(unkItem?.state).toBe("unknown");
    expect(unkItem?.links).toEqual([{ kind: "none", reason: "no pull request and no ticket" }]);
    assertAllLinksValid(retryScene);
  });

  it("R5.4 Dependency waits: sums prerequisite held_count only, truncates at 10, handles partial failures", () => {
    const rows = Array.from({ length: 12 }, (_, idx) =>
      makeWaitingRow({
        key: `prereq:t-${idx}`,
        ticket: { id: `t-${idx}`, external_id: `lg-b-${String(idx).padStart(2, "0")}`, title: `B${idx}` },
        held_count: idx === 0 ? 10 : 1,
        text: `blocks ${idx}`,
      }),
    );
    const board = makeWaitingBoard("loregarden", rows, {
      you: [makeWaitingRow({ key: "blk:1", source: "blocked", held_count: 99 })],
      outside: [makeWaitingRow({ key: "ext:1", source: "wait", held_count: 50 })],
    });
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        dependencyWaits: [
          { workspaceSlug: "loregarden", ...sourceRead(board, FIXED_NOW - 10_000) },
          { workspaceSlug: "other", data: undefined, readAt: null, error: "502" },
        ],
      }),
      FIXED_NOW,
    );
    const dep = findQueue(scene, "dependency-waits");
    expect(dep.depth).toBe(21); // 10 + 11*1; blocked(99) and wait(50) excluded
    expect(dep.held).toBeNull();
    expect(dep.capacity).toBeNull();
    expect(dep.items).toHaveLength(10);
    expect(dep.itemsTruncated).toBe(2);
    expect(dep.oldestAgeSeconds).toBeNull();
    expect(dep.partial).toEqual(["other"]);
    expect(dep.stale).toBe(true);
    expect(dep.error).toBe("failed: other");
    expect(dep.head).toEqual({ itemId: "blocker:t-0", reason: "blocks 0" });
    assertAllLinksValid(scene);

    // Partial failure with 0 loaded depth -> unavailable, never empty
    const partialZero = buildQueueScene(
      makeHealthyEmptyReads({
        dependencyWaits: [
          { workspaceSlug: "loregarden", ...sourceRead(makeWaitingBoard("loregarden", [])) },
          { workspaceSlug: "other", data: undefined, readAt: null, error: "502" },
        ],
      }),
      FIXED_NOW,
    );
    const depZero = findQueue(partialZero, "dependency-waits");
    expect(depZero.state).toBe("unavailable");
    expect(depZero.unavailableReason).toBe("failed: other");
    expect(depZero.partial).toEqual(["other"]);
  });

  it("R5.5 Inbox: counts pending/undefined/unknown, excludes resolved, keeps operator_question as item kind", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: sourceRead([
          makeApproval({ id: "a-old", kind: "operator_question", status: "pending", created_at: isoSecondsAgo(600) }),
          makeApproval({ id: "a-new", kind: "workflow_gate", status: undefined, created_at: isoSecondsAgo(60), ticket_id: "" }),
          makeApproval({ id: "a-done", status: "approved" }),
          makeApproval({ id: "a-rej", status: "rejected" }),
          makeApproval({ id: "a-ign", status: "ignored" }),
          makeApproval({ id: "a-unk", status: "mystery" as unknown as Approval["status"], created_at: isoSecondsAgo(30) }),
        ]),
      }),
      FIXED_NOW,
    );
    const inbox = findQueue(scene, "inbox");
    expect(inbox.depth).toBe(3);
    expect(inbox.held).toBeNull();
    expect(inbox.head).toEqual({ itemId: "approval:a-old", reason: "awaiting a person (operator_question)" });
    expect(inbox.items.find((i) => i.id === "approval:a-old")?.kind).toBe("operator_question");
    expect(inbox.items.find((i) => i.id === "approval:a-unk")?.state).toBe("unknown");
    expect(inbox.items.find((i) => i.id === "approval:a-new")?.links).toEqual([
      { kind: "none", reason: "workspace card, no ticket" },
    ]);
    assertAllLinksValid(scene);
  });
});
