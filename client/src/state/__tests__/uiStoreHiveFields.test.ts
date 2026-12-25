/**
 * The panel's persisted fields go with the panel, and `hiveSkin` stays.
 *
 * `lg-hive-workplace-900`, requirement **R28-d**. Dropping a persisted field is
 * the risk: a blob written by the old build still carries `hiveView` and
 * `hiveSpeedIndex`, and the rehydrate step that read `state.hiveView`
 * (`uiStore.ts:539`) is gone with them. An old blob must rehydrate without
 * throwing, and `hiveSkin` — which the Floor reads to pick its layout — must
 * still resolve.
 *
 * Written before the fields are removed.
 */

import { useUiStore } from "../uiStore";

/** The persist key (`uiStore.ts`'s `name`). */
const PERSIST_KEY = "loregarden-ui";

const OLD_BLOB = JSON.stringify({
  version: 3,
  state: {
    hiveSkin: "officeplace",
    hiveView: "map",
    hiveSpeedIndex: 4,
    inboxCollapsed: ["approvals/blobert"],
  },
});

beforeEach(() => {
  window.localStorage.clear();
});

describe("the store's shape (R28-d)", () => {
  it("has no hiveView and no hiveSpeedIndex", () => {
    const state = useUiStore.getState() as unknown as Record<string, unknown>;

    expect(state.hiveView).toBeUndefined();
    expect(state.hiveSpeedIndex).toBeUndefined();
    expect(state.setHiveView).toBeUndefined();
    expect(state.setHiveSpeedIndex).toBeUndefined();
  });

  it("keeps hiveSkin and its setter, which the Floor reads", () => {
    const state = useUiStore.getState() as unknown as Record<string, unknown>;

    expect(typeof state.hiveSkin).toBe("string");
    expect(typeof state.setHiveSkin).toBe("function");
  });

  it("has the non-persisted inboxFocusRun beside inboxOpen (R14)", () => {
    const state = useUiStore.getState() as unknown as Record<string, unknown>;

    expect(state.inboxFocusRun).toBeNull();
    expect(typeof state.setInboxFocusRun).toBe("function");
  });
});

describe("rehydrating an old blob (R28-d)", () => {
  it("does not throw, and leaves hiveSkin resolved", () => {
    window.localStorage.setItem(PERSIST_KEY, OLD_BLOB);

    expect(() => useUiStore.persist.rehydrate()).not.toThrow();
    expect(useUiStore.getState().hiveSkin).toBe("officeplace");
  });

  it("does not resurrect the dropped fields from the blob", () => {
    window.localStorage.setItem(PERSIST_KEY, OLD_BLOB);
    useUiStore.persist.rehydrate();

    const state = useUiStore.getState() as unknown as Record<string, unknown>;
    expect(state.hiveView).toBeUndefined();
    expect(state.hiveSpeedIndex).toBeUndefined();
  });

  it("keeps the fields it does persist", () => {
    // A migration that drops the whole blob rather than two keys would pass
    // the two tests above and lose the operator's drawer folding.
    window.localStorage.setItem(PERSIST_KEY, OLD_BLOB);
    useUiStore.persist.rehydrate();

    expect(useUiStore.getState().inboxCollapsed).toEqual(["approvals/blobert"]);
  });

  it("does not persist inboxFocusRun (R14's constraint)", () => {
    useUiStore.getState().setInboxFocusRun({
      runId: "run-1",
      ticketId: "ticket-1",
      workspaceSlug: "blobert",
      agentId: "spec",
      stageKey: "spec",
      ticketTitle: "A ticket",
      status: "awaiting",
    });

    const stored = window.localStorage.getItem(PERSIST_KEY) ?? "";
    expect(stored).not.toContain("inboxFocusRun");
  });
});
