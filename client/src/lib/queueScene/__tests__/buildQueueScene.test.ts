import {
  assertAllLinksValid,
  findQueue,
  FIXED_NOW,
  isoSecondsAgo,
  makeActiveRun,
  makeApproval,
  makeCapacityStatus,
  makeHealthyEmptyReads,
  makeLaneEntry,
  makeLeaseRow,
  makeMergeEntry,
  makeMergeOverview,
  makeQueueLane,
  makeWaitingBoard,
  makeWaitingRow,
  sourceRead,
} from "../../../test/fixtures/queue-scene";
import { buildQueueScene } from "../buildQueueScene";
import {
  DEPENDENCY_ITEMS_SHOWN,
  FULL_AT_FREE_SLOTS,
  GROWING_HEAD_WAIT_SECONDS,
  MEASURED_PEAKS,
  OVERDUE_ITEM_WAIT_SECONDS,
  STALLED_HEAD_WAIT_SECONDS,
} from "../thresholds";
import { UNDRAWN_QUEUES } from "../undrawn";

describe("buildQueueScene — core contract, source reads, precedence, thresholds, undrawn", () => {
  it("R1 & R5: returns queues in deterministic canonical order", () => {
    const reads = makeHealthyEmptyReads({
      lanes: sourceRead([
        makeQueueLane({ slot_number: 3 }),
        makeQueueLane({ slot_number: 1 }),
        makeQueueLane({ slot_number: 2 }),
      ]),
      merge: sourceRead(
        makeMergeOverview([
          { workspace_slug: "zeta", entries: [], head_id: null },
          { workspace_slug: "alpha", entries: [], head_id: null },
        ]),
      ),
    });

    const scene = buildQueueScene(reads, FIXED_NOW);
    expect(scene.queues.map((q) => q.id)).toEqual([
      "lane:1",
      "lane:2",
      "lane:3",
      "capacity:host",
      "capacity:docker",
      "merge:alpha",
      "merge:zeta",
      "dependency-waits",
      "inbox",
    ]);
    assertAllLinksValid(scene);
  });

  it("R3: resolves all four SourceRead rows for every queue source and handles readAt null", () => {
    const notRead = buildQueueScene(
      {
        lanes: { data: undefined, readAt: null, error: null },
        capacity: { data: undefined, readAt: null, error: null },
        merge: { data: undefined, readAt: null, error: null },
        dependencyWaits: [],
        inbox: { data: undefined, readAt: null, error: null },
        disk: { data: undefined, readAt: null, error: null },
      },
      FIXED_NOW,
    );
    for (const id of ["lanes", "capacity:host", "capacity:docker", "merge", "dependency-waits", "inbox"]) {
      const q = findQueue(notRead, id);
      expect(q.state).toBe("unavailable");
      expect(q.unavailableReason).toBe("not read yet");
      expect(q.depth).toBeNull();
      expect(q.held).toBeNull();
      expect(q.capacity).toBeNull();
      expect(q.oldestAgeSeconds).toBeNull();
      expect(q.items).toEqual([]);
      expect(q.head).toBeNull();
      expect(q.stale).toBe(false);
      expect(q.readAt).toBeNull();
      expect(q.readAgeSeconds).toBeNull();
    }

    const erroredNoData = buildQueueScene(
      {
        lanes: { data: undefined, readAt: FIXED_NOW - 12_900, error: "socket closed" },
        capacity: { data: undefined, readAt: FIXED_NOW - 12_900, error: "503" },
        merge: { data: undefined, readAt: FIXED_NOW - 12_900, error: "timeout" },
        dependencyWaits: [{ workspaceSlug: "loregarden", data: undefined, readAt: null, error: "boom" }],
        inbox: { data: undefined, readAt: FIXED_NOW - 12_900, error: "offline" },
        disk: { data: undefined, readAt: null, error: "disk err" },
      },
      FIXED_NOW,
    );
    expect(findQueue(erroredNoData, "lanes").unavailableReason).toBe("socket closed");
    expect(findQueue(erroredNoData, "lanes").error).toBe("socket closed");
    expect(findQueue(erroredNoData, "lanes").readAgeSeconds).toBe(12);
    expect(findQueue(erroredNoData, "capacity:host").unavailableReason).toBe("503");
    expect(findQueue(erroredNoData, "merge").unavailableReason).toBe("timeout");
    expect(findQueue(erroredNoData, "dependency-waits").unavailableReason).toBe("failed: loregarden");
    expect(findQueue(erroredNoData, "inbox").unavailableReason).toBe("offline");

    const staleWithData = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: { data: [makeApproval()], readAt: FIXED_NOW - 30_400, error: "refresh failed" },
        lanes: { data: [makeQueueLane({ slot_number: 1 })], readAt: null, error: null },
      }),
      FIXED_NOW,
    );
    const inbox = findQueue(staleWithData, "inbox");
    expect(inbox.state).toBe("normal");
    expect(inbox.depth).toBe(1);
    expect(inbox.stale).toBe(true);
    expect(inbox.error).toBe("refresh failed");
    expect(inbox.readAgeSeconds).toBe(30);
    expect(inbox.unavailableReason).toBeNull();

    const laneNoReadAt = findQueue(staleWithData, "lane:1");
    expect(laneNoReadAt.readAt).toBeNull();
    expect(laneNoReadAt.readAgeSeconds).toBeNull();
  });

  it("R4: enforces queue-state precedence across every adjacent pair", () => {
    // 1. unavailable beats overflowing (handled by R3: no data -> unavailable)
    // 2. overflowing beats stalled (lane peak = 2; 3 waiters with head >= 201m)
    const overflowVsStalled = buildQueueScene(
      makeHealthyEmptyReads({
        lanes: sourceRead([
          makeQueueLane({
            slot_number: 1,
            running: makeActiveRun({ status: "repairing" }),
            waiting: [
              makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 201 * 60 + 10 }),
              makeLaneEntry({ entry_id: "e2", position: 2, wait_seconds: 60 }),
              makeLaneEntry({ entry_id: "e3", position: 3, wait_seconds: 60 }),
            ],
          }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(overflowVsStalled, "lane:1").state).toBe("overflowing");

    // 3. stalled beats retrying (depth <= peak, head >= 201m, running repairing)
    const stalledVsRetrying = buildQueueScene(
      makeHealthyEmptyReads({
        lanes: sourceRead([
          makeQueueLane({
            slot_number: 1,
            running: makeActiveRun({ status: "repairing" }),
            waiting: [makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 201 * 60 })],
          }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(stalledVsRetrying, "lane:1").state).toBe("stalled");

    // 4. retrying beats full (running repairing -> held 1/1 full, head < 201m)
    const retryingVsFull = buildQueueScene(
      makeHealthyEmptyReads({
        lanes: sourceRead([
          makeQueueLane({
            slot_number: 1,
            running: makeActiveRun({ status: "repairing" }),
            waiting: [makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 60 * 60 })],
          }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(retryingVsFull, "lane:1").state).toBe("retrying");

    // 5. full beats growing (running normal -> held 1/1 full, head >= 56m and < 201m)
    const fullVsGrowing = buildQueueScene(
      makeHealthyEmptyReads({
        lanes: sourceRead([
          makeQueueLane({
            slot_number: 1,
            running: makeActiveRun({ status: "running" }),
            waiting: [makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 60 * 60 })],
          }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(fullVsGrowing, "lane:1").state).toBe("full");

    // 6. growing beats empty/normal (no running, head >= 56m)
    const growing = buildQueueScene(
      makeHealthyEmptyReads({
        lanes: sourceRead([
          makeQueueLane({
            slot_number: 1,
            running: null,
            waiting: [makeLaneEntry({ entry_id: "e1", position: 1, wait_seconds: 56 * 60 })],
          }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(growing, "lane:1").state).toBe("growing");

    // 7. empty when depth === 0 && (held === 0 || held === null)
    const emptyScene = buildQueueScene(makeHealthyEmptyReads(), FIXED_NOW);
    expect(findQueue(emptyScene, "lane:1").state).toBe("empty");
    expect(findQueue(emptyScene, "inbox").state).toBe("empty");

    // 8. normal when depth > 0 and below growing/full/etc.
    const normalScene = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: sourceRead([makeApproval({ created_at: isoSecondsAgo(60) })]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(normalScene, "inbox").state).toBe("normal");
  });

  it("R6: exports exact measured thresholds and pins both sides of every boundary", () => {
    expect(GROWING_HEAD_WAIT_SECONDS).toBe(56 * 60);
    expect(STALLED_HEAD_WAIT_SECONDS).toBe(201 * 60);
    expect(OVERDUE_ITEM_WAIT_SECONDS).toBe(201 * 60);
    expect(FULL_AT_FREE_SLOTS).toBe(0);
    expect(DEPENDENCY_ITEMS_SHOWN).toBe(10);
    expect(MEASURED_PEAKS).toEqual({
      laneWaiting: 2,
      capacityWaiting: 13,
      capacityHeld: 9,
      merge: 5,
      runs: 8,
      approvals: 14,
      dependencyWaits: 625,
    });

    const at = (seconds: number) =>
      findQueue(
        buildQueueScene(
          makeHealthyEmptyReads({
            inbox: sourceRead([makeApproval({ created_at: isoSecondsAgo(seconds) })]),
          }),
          FIXED_NOW,
        ),
        "inbox",
      );

    expect(at(56 * 60 - 1).state).toBe("normal");
    expect(at(56 * 60).state).toBe("growing");
    expect(at(201 * 60 - 1).state).toBe("growing");
    expect(at(201 * 60 - 1).items[0].state).toBe("queued");
    expect(at(201 * 60).state).toBe("stalled");
    expect(at(201 * 60).items[0].state).toBe("overdue");
  });

  it("R5.6: oldestAgeSeconds is null when depth is 0 or any counted item has null age", () => {
    const empty = buildQueueScene(makeHealthyEmptyReads(), FIXED_NOW);
    expect(findQueue(empty, "inbox").oldestAgeSeconds).toBeNull();

    const mixedAges = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: sourceRead([
          makeApproval({ id: "a1", created_at: isoSecondsAgo(300) }),
          makeApproval({ id: "a2", created_at: undefined }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(mixedAges, "inbox").oldestAgeSeconds).toBeNull();

    const allKnown = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: sourceRead([
          makeApproval({ id: "a1", created_at: isoSecondsAgo(120) }),
          makeApproval({ id: "a2", created_at: isoSecondsAgo(450) }),
        ]),
      }),
      FIXED_NOW,
    );
    expect(findQueue(allKnown, "inbox").oldestAgeSeconds).toBe(450);
  });

  it("R9: UNDRAWN_QUEUES lists the exact five unmeasured queues with non-empty needs and no id collisions", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(makeCapacityStatus({ waiting: [makeLeaseRow({ status: "waiting" })] })),
        merge: sourceRead(
          makeMergeOverview([{ workspace_slug: "loregarden", entries: [makeMergeEntry()], head_id: "mq-1" }]),
        ),
        dependencyWaits: [
          { workspaceSlug: "loregarden", ...sourceRead(makeWaitingBoard("loregarden", [makeWaitingRow()])) },
        ],
      }),
      FIXED_NOW,
    );

    expect(scene.undrawn).toEqual(UNDRAWN_QUEUES);
    expect(UNDRAWN_QUEUES.map((u) => u.id)).toEqual([
      "gpu-jobs",
      "docker-pods",
      "rate-limits",
      "dead-letters",
      "network-queue",
    ]);
    const builtIds = scene.queues.map((q) => q.id);
    for (const u of UNDRAWN_QUEUES) {
      expect(u.label.trim().length).toBeGreaterThan(0);
      expect(u.needs.trim().length).toBeGreaterThan(0);
      expect(u.why.trim().length).toBeGreaterThan(0);
      for (const builtId of builtIds) {
        expect(builtId).not.toBe(u.id);
        expect(builtId.startsWith(`${u.id}:`)).toBe(false);
        expect(u.id.startsWith(`${builtId}:`)).toBe(false);
      }
    }
  });
});
