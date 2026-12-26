import {
  findQueue,
  FIXED_NOW,
  isoSecondsAgo,
  makeApproval,
  makeCapacityStatus,
  makeHealthyEmptyReads,
  makeLeaseRow,
  makeMergeEntry,
  makeMergeOverview,
  makeShortfall,
  sourceRead,
} from "../../../test/fixtures/queue-scene";
import { buildQueueScene } from "../buildQueueScene";

describe("buildQueueScene — adversarial / mutation-killing tests (break pass)", () => {
  it("clamps future readAt and item timestamps to 0 instead of returning negative ages (clock skew)", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: {
          data: [makeApproval({ id: "future", created_at: isoSecondsAgo(-120) })],
          readAt: FIXED_NOW + 15_000,
          error: null,
        },
      }),
      FIXED_NOW,
    );
    const inbox = findQueue(scene, "inbox");
    expect(inbox.readAgeSeconds).toBe(0);
    expect(inbox.items[0].ageSeconds).toBe(0);
    expect(inbox.oldestAgeSeconds).toBe(0);
  });

  it("capacity waiter precedence: poll_stalled beats priority_reason and overdue (kills flipped branch order)", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(
          makeCapacityStatus({
            waiting: [
              makeLeaseRow({
                lease_id: "w-all",
                pool: "host",
                status: "waiting",
                position: 1,
                poll_stalled: true,
                priority_reason: "urgent",
                waiting_seconds: 300 * 60,
              }),
            ],
          }),
        ),
      }),
      FIXED_NOW,
    );
    expect(findQueue(scene, "capacity:host").items[0].state).toBe("blocked");
  });

  it("capacity head_shortfall never leaks outside_load into head.reason (kills accidental load formatting)", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        capacity: sourceRead(
          makeCapacityStatus({
            head_shortfall: [makeShortfall({ pool: "host", resource: "cpus", needed: 4, free: 1, outside_load: 7 })],
            waiting: [makeLeaseRow({ lease_id: "w1", pool: "host", status: "waiting", position: 1 })],
          }),
        ),
      }),
      FIXED_NOW,
    );
    const reason = findQueue(scene, "capacity:host").head?.reason ?? "";
    expect(reason).toBe("short of cpus in host pool: needs 4, 1 free");
    expect(reason).not.toContain("7");
    expect(reason).not.toContain("outside");
  });

  it("merge finished entries with high attempts or old enqueued_at never trigger retrying, stalled, or non-null oldestAgeSeconds", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        merge: sourceRead(
          makeMergeOverview([
            {
              workspace_slug: "loregarden",
              head_id: null,
              entries: [
                makeMergeEntry({
                  id: "old-fail",
                  state: "failed",
                  attempts: 5,
                  enqueued_at: isoSecondsAgo(10 * 3600),
                  state_changed_at: isoSecondsAgo(3600),
                }),
              ],
            },
          ]),
        ),
      }),
      FIXED_NOW,
    );
    const mq = findQueue(scene, "merge:loregarden");
    expect(mq.depth).toBe(0);
    expect(mq.held).toBe(0);
    expect(mq.state).toBe("empty");
    expect(mq.oldestAgeSeconds).toBeNull();
    expect(mq.head).toBeNull();
  });

  it("unparseable inbox created_at yields ageSeconds null (never NaN) and oldestAgeSeconds null", () => {
    const scene = buildQueueScene(
      makeHealthyEmptyReads({
        inbox: sourceRead([makeApproval({ id: "bad-ts", created_at: "not-a-timestamp" })]),
      }),
      FIXED_NOW,
    );
    const inbox = findQueue(scene, "inbox");
    expect(inbox.items[0].ageSeconds).toBeNull();
    expect(inbox.oldestAgeSeconds).toBeNull();
    expect(inbox.state).toBe("normal");
  });

  it("determinism & purity: repeated calls with same (reads, now) return deep-equal scenes and expose no load fields on DrawableQueue", () => {
    const reads = makeHealthyEmptyReads();
    const a = buildQueueScene(reads, FIXED_NOW);
    const b = buildQueueScene(reads, FIXED_NOW);
    expect(a).toEqual(b);
    for (const q of a.queues) {
      expect("utilisation" in q).toBe(false);
      expect("utilization" in q).toBe(false);
      expect("load" in q).toBe(false);
    }
  });
});
