import {
  assertAllLinksValid,
  findQueue,
  FIXED_NOW,
  isoSecondsAgo,
  makeActiveRun,
  makeApproval,
  makeCapacityStatus,
  makeDiskOverview,
  makeHealthyEmptyReads,
  makeLaneEntry,
  makeLeaseRow,
  makeMergeEntry,
  makeMergeOverview,
  makeHostSummary,
  makeQueueLane,
  makeShortfall,
  makeWaitingBoard,
  makeWaitingRow,
  sourceRead,
} from "../../../test/fixtures/queue-scene";
import { buildQueueScene } from "../buildQueueScene";

describe("buildQueueScene — machine level (R7), depth/load separation (R8), measured peaks (R10)", () => {
  it("R7: computes cpu, memory and disk levels unclamped, and marks unavailable on missing ceiling or disabled ledger", () => {
    const healthy = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(
          makeCapacityStatus({
            host: makeHostSummary({
              ceiling: { cpus: 10, memory_mb: 20000, leases: 9, source: "probe", probed_at: null, error: "" },
              in_use: { cpus: 12, memory_mb: 10000, leases: 2 },
              external_cpus: 3,
              memory: { total_mb: 32768, used_mb: 24576, swap_used_mb: 0, error: "" },
            }),
          }),
        ),
        disk: sourceRead(makeDiskOverview(750, 1000)),
      }),
      FIXED_NOW,
    );

    expect(healthy.machine.cpu).toEqual({
      kind: "level",
      used: 15,
      total: 10,
      fraction: 1.5, // unclamped
      basis: "ledger plus outside load",
    });
    expect(healthy.machine.memory).toEqual({
      kind: "level",
      used: 24576,
      total: 32768,
      fraction: 0.75,
      basis: "measured in use, reserved or not",
    });
    expect(healthy.machine.disk).toEqual({
      kind: "level",
      used: 750,
      total: 1000,
      fraction: 0.75,
      basis: "volume",
    });

    const zeroCeiling = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(
          makeCapacityStatus({
            host: makeHostSummary({
              ceiling: { cpus: 0, memory_mb: 0, leases: 0, source: "unknown", probed_at: null, error: "" },
              memory: { total_mb: 32768, used_mb: null, swap_used_mb: 0, error: "could not read memory in use: no" },
            }),
          }),
        ),
        disk: sourceRead(makeDiskOverview(100, 0)),
      }),
      FIXED_NOW,
    );
    expect(zeroCeiling.machine.cpu).toEqual({ kind: "unavailable", reason: "no ceiling" });
    expect(zeroCeiling.machine.memory).toEqual({ kind: "unavailable", reason: "could not read memory in use: no" });
    expect(zeroCeiling.machine.disk).toEqual({ kind: "unavailable", reason: "no ceiling" });

    const disabled = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(makeCapacityStatus({ enabled: false })),
        disk: { data: undefined, readAt: null, error: "disk down" },
      }),
      FIXED_NOW,
    );
    expect(disabled.machine.cpu).toEqual({ kind: "unavailable", reason: "capacity ledger disabled" });
    expect(disabled.machine.memory).toEqual({ kind: "unavailable", reason: "capacity ledger disabled" });
    expect(disabled.machine.disk).toEqual({ kind: "unavailable", reason: "disk down" });
  });

  it("R8: sweeping host load and disk from 0% to 150% of ceiling leaves scene.queues deep-equal while scene.machine changes", () => {
    const fractions = [0, 0.5, 1.0, 1.5];
    const scenes = fractions.map((f) => {
      const cpusUsed = Math.round(12 * f);
      const memUsed = Math.round(24576 * f);
      const extCpus = Math.round(4 * f);
      const diskUsed = Math.round(1000 * f);
      return buildQueueScene(
        makeHealthyEmptyReads({
          capacity: sourceRead(
            makeCapacityStatus({
              host: makeHostSummary({
                ceiling: { cpus: 12, memory_mb: 24576, leases: 9, source: "probe", probed_at: null, error: "" },
                in_use: { cpus: cpusUsed, memory_mb: memUsed, leases: 2 },
                external_cpus: extCpus,
                available: { cpus: 12 - cpusUsed, memory_mb: 24576 - memUsed, leases: 7 },
                available_after_load: { cpus: 12 - cpusUsed - extCpus },
                memory: { total_mb: 24576, used_mb: memUsed, swap_used_mb: 0, error: "" },
              }),
              head_shortfall: [makeShortfall({ pool: "host", resource: "cpus", needed: 4, free: 2, outside_load: extCpus })],
              holders: [makeLeaseRow({ lease_id: "h1", pool: "host", status: "held" })],
              waiting: [makeLeaseRow({ lease_id: "w1", pool: "host", status: "waiting", position: 1 })],
            }),
          ),
          disk: sourceRead(makeDiskOverview(diskUsed, 1000)),
        }),
        FIXED_NOW,
      );
    });

    for (let i = 1; i < scenes.length; i += 1) {
      expect(scenes[i].queues).toEqual(scenes[0].queues);
      expect(scenes[i].machine).not.toEqual(scenes[0].machine);
    }
    for (const scene of scenes) {
      assertAllLinksValid(scene);
    }
  });

  it("R10: covers zero, measured peak, peak + 1, and 5x peak for every source with exact depth/held and overflowing only above peak", () => {
    const buildAt = (opts: {
      lanesRunning: number;
      laneWaiters: number;
      capWaiters: number;
      capHolders: number;
      merges: number;
      approvals: number;
      depWaits: number;
    }) => {
      const lanes = Array.from({ length: Math.max(1, opts.lanesRunning) }, (_, i) =>
        makeQueueLane({
          slot_number: i + 1,
          running: i < opts.lanesRunning ? makeActiveRun({ run_id: `r-${i}`, ticket_id: `t-r-${i}`, slot_number: i + 1 }) : null,
          waiting:
            i === 0
              ? Array.from({ length: opts.laneWaiters }, (__, w) =>
                  makeLaneEntry({ entry_id: `lw-${w}`, ticket_id: `t-lw-${w}`, position: w + 1, wait_seconds: 60 }),
                )
              : [],
        }),
      );
      const holders = Array.from({ length: opts.capHolders }, (_, i) =>
        makeLeaseRow({ lease_id: `ch-${i}`, pool: "host", status: "held", held_seconds: 60 }),
      );
      const waiting = Array.from({ length: opts.capWaiters }, (_, i) =>
        makeLeaseRow({ lease_id: `cw-${i}`, pool: "host", status: "waiting", position: i + 1, waiting_seconds: 60 }),
      );
      const mergeEntries = Array.from({ length: opts.merges }, (_, i) =>
        makeMergeEntry({ id: `mq-${i}`, state: "queued", ahead: i, enqueued_at: isoSecondsAgo(60) }),
      );
      const approvalRows = Array.from({ length: opts.approvals }, (_, i) =>
        makeApproval({ id: `ap-${i}`, created_at: isoSecondsAgo(60) }),
      );
      const depRows =
        opts.depWaits > 0
          ? [makeWaitingRow({ key: "prereq:big", held_count: opts.depWaits })]
          : [];

      const scene = buildQueueScene(
        makeHealthyEmptyReads({
          lanes: sourceRead(lanes),
          capacity: sourceRead(makeCapacityStatus({ holders, waiting })),
          merge: sourceRead(
            makeMergeOverview([{ workspace_slug: "loregarden", entries: mergeEntries, head_id: mergeEntries[0]?.id ?? null }]),
          ),
          dependencyWaits: [{ workspaceSlug: "loregarden", ...sourceRead(makeWaitingBoard("loregarden", depRows)) }],
          inbox: sourceRead(approvalRows),
        }),
        FIXED_NOW,
      );
      assertAllLinksValid(scene);
      return scene;
    };

    // Zero
    const zero = buildAt({ lanesRunning: 0, laneWaiters: 0, capWaiters: 0, capHolders: 0, merges: 0, approvals: 0, depWaits: 0 });
    expect(findQueue(zero, "lane:1").depth).toBe(0);
    expect(findQueue(zero, "lane:1").held).toBe(0);
    expect(findQueue(zero, "capacity:host").depth).toBe(0);
    expect(findQueue(zero, "capacity:host").held).toBe(0);
    expect(findQueue(zero, "merge:loregarden").depth).toBe(0);
    expect(findQueue(zero, "dependency-waits").depth).toBe(0);
    expect(findQueue(zero, "inbox").depth).toBe(0);

    // Exact measured peak -> NOT overflowing
    const peak = buildAt({ lanesRunning: 8, laneWaiters: 2, capWaiters: 13, capHolders: 9, merges: 5, approvals: 14, depWaits: 625 });
    expect(findQueue(peak, "lane:1").depth).toBe(2);
    expect(findQueue(peak, "lane:1").state).not.toBe("overflowing");
    expect(findQueue(peak, "capacity:host").depth).toBe(13);
    expect(findQueue(peak, "capacity:host").held).toBe(9);
    expect(findQueue(peak, "capacity:host").state).not.toBe("overflowing");
    expect(findQueue(peak, "merge:loregarden").depth).toBe(5);
    expect(findQueue(peak, "merge:loregarden").state).not.toBe("overflowing");
    expect(findQueue(peak, "dependency-waits").depth).toBe(625);
    expect(findQueue(peak, "dependency-waits").state).not.toBe("overflowing");
    expect(findQueue(peak, "inbox").depth).toBe(14);
    expect(findQueue(peak, "inbox").state).not.toBe("overflowing");

    // Peak + 1 -> overflowing
    const overOne = buildAt({ lanesRunning: 8, laneWaiters: 3, capWaiters: 14, capHolders: 9, merges: 6, approvals: 15, depWaits: 626 });
    expect(findQueue(overOne, "lane:1").state).toBe("overflowing");
    expect(findQueue(overOne, "capacity:host").state).toBe("overflowing");
    expect(findQueue(overOne, "merge:loregarden").state).toBe("overflowing");
    expect(findQueue(overOne, "dependency-waits").state).toBe("overflowing");
    expect(findQueue(overOne, "inbox").state).toBe("overflowing");

    // 5x peak -> exact depth/held and overflowing
    const fiveX = buildAt({ lanesRunning: 40, laneWaiters: 10, capWaiters: 65, capHolders: 45, merges: 25, approvals: 70, depWaits: 3125 });
    expect(findQueue(fiveX, "lane:1").depth).toBe(10);
    expect(findQueue(fiveX, "lane:1").state).toBe("overflowing");
    expect(findQueue(fiveX, "capacity:host").depth).toBe(65);
    expect(findQueue(fiveX, "capacity:host").held).toBe(45);
    expect(findQueue(fiveX, "capacity:host").state).toBe("overflowing");
    expect(findQueue(fiveX, "merge:loregarden").depth).toBe(25);
    expect(findQueue(fiveX, "merge:loregarden").state).toBe("overflowing");
    expect(findQueue(fiveX, "dependency-waits").depth).toBe(3125);
    expect(findQueue(fiveX, "dependency-waits").state).toBe("overflowing");
    expect(findQueue(fiveX, "inbox").depth).toBe(70);
    expect(findQueue(fiveX, "inbox").state).toBe("overflowing");
  });
});
