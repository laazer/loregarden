import { announceQueueEvent, queueEventToToast } from "../queueNotifications";
import { useNotificationStore } from "../../state/notificationStore";
import { useToastStore } from "../../state/toastStore";

beforeEach(() => {
  useToastStore.getState().clear();
  useNotificationStore.getState().clear();
});

describe("queueEventToToast", () => {
  test("names the ticket and stage on a completed run", () => {
    const toast = queueEventToToast({
      type: "run_completed",
      data: {
        runId: "run-abc12345",
        status: "succeeded",
        ticketTitle: "Bootstrap vertical slice",
        stageKey: "implement",
        agentId: "backend_implementer",
      },
    });

    expect(toast).toMatchObject({ tone: "success", title: "Run complete" });
    expect(toast.message).toContain("Bootstrap vertical slice");
    expect(toast.message).toContain("implement");
  });

  test("falls back to the agent when stage is missing", () => {
    const toast = queueEventToToast({
      type: "run_completed",
      data: {
        runId: "run-abc12345",
        status: "failed",
        ticketTitle: "Fix queue",
        agentId: "debugger",
      },
    });

    expect(toast).toMatchObject({ tone: "error", title: "Run failed" });
    expect(toast.message).toContain("Fix queue");
    expect(toast.message).toContain("debugger");
  });

  test("a promotion names the ticket, step, and slot", () => {
    const toast = queueEventToToast({
      type: "queue_promoted",
      data: {
        runId: "run-abc12345",
        slotNumber: 2,
        ticketTitle: "Bootstrap vertical slice",
        stageKey: "implement",
      },
    });

    expect(toast).toMatchObject({ tone: "info", title: "Run promoted" });
    expect(toast.message).toMatch(/Bootstrap vertical slice · implement/);
    expect(toast.message).toMatch(/slot 2/);
  });

  test("an error event carries the server message", () => {
    expect(
      queueEventToToast({
        type: "error",
        data: { runId: "run-1", message: "Failed to create run: no slots" },
      }),
    ).toMatchObject({
      tone: "error",
      title: "Queue error",
      message: "Failed to create run: no slots",
      duration: 0,
    });
  });
});

describe("announceQueueEvent", () => {
  test("records a durable inbox notification alongside the toast", () => {
    announceQueueEvent({
      type: "run_completed",
      timestamp: "2026-07-30T10:00:00Z",
      data: {
        runId: "run-abc12345",
        status: "succeeded",
        ticketId: "ticket-1",
        ticketTitle: "Bootstrap vertical slice",
        stageKey: "implement",
      },
    });

    expect(useToastStore.getState().toasts).toHaveLength(1);
    expect(useNotificationStore.getState().notifications).toHaveLength(1);
    expect(useNotificationStore.getState().notifications[0]).toMatchObject({
      tone: "success",
      title: "Run complete",
      ticketId: "ticket-1",
      runId: "run-abc12345",
    });
    expect(useNotificationStore.getState().notifications[0].message).toContain(
      "Bootstrap vertical slice",
    );
  });
});

// lg-external-harness-1212. The trigger is server-driven: `QueueNotificationsHost`
// is session-mounted on the `queueSocket`, so a crash-looping queue or any retry
// loop choosing the same `message` drives the rate at which this arm fires, and
// `announceQueueEvent` discards `pushToast`'s return value.
describe("A2 — a server-driven queue error mints no claim nobody can release", () => {
  const QUEUE_ERROR = {
    type: "error" as const,
    timestamp: "2026-10-17T03:00:00Z",
    // No `data.message`, so the constant fallback supplies the text — which is
    // what makes two events byte-identical and the dedupe branch the path they
    // take.
    data: { runId: "run-1" },
  };

  test("two identical events leave one toast whose claim set is empty", () => {
    // Verified through the real caller rather than by grep: A2 is a claim about
    // what the 81 discarding sites do to the store, and `announceQueueEvent` is
    // the one of them the server can drive.
    //
    // Empty, not merely bounded. A cap on appends would bound the COUNT of
    // unreleasable claims without removing any, so this assertion is what rules
    // out the filing's "minimal alternative" — A1 and A6 would both pass under
    // a cap.
    announceQueueEvent({ ...QUEUE_ERROR });
    announceQueueEvent({ ...QUEUE_ERROR });

    const toasts = useToastStore.getState().toasts;
    expect(toasts).toHaveLength(1);
    expect(toasts[0].message).toBe("The queue reported a failure.");
    expect(toasts[0].duration).toBe(0);
    expect(toasts[0].claims).toEqual([]);
  });

  test("a crash loop's worth of them is still one toast holding nothing", () => {
    for (let i = 0; i < 1000; i += 1) announceQueueEvent({ ...QUEUE_ERROR });

    const toasts = useToastStore.getState().toasts;
    expect(toasts).toHaveLength(1);
    expect(toasts[0].claims).toEqual([]);
    // The durable inbox is the surface that is SUPPOSED to accumulate, and it
    // is unaffected by this ticket: the growth being fixed is inside one toast,
    // not in the notification log beside it.
    expect(useNotificationStore.getState().notifications.length).toBeGreaterThan(0);
  });
});
