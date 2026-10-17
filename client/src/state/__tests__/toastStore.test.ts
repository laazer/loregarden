import { ApiError } from "../../api/client";
import { describeError, toastActionFailed, useToastStore } from "../toastStore";

beforeEach(() => {
  useToastStore.getState().clear();
});

it("reports an action failure with the server's detail", () => {
  toastActionFailed("Delete ticket", new ApiError(409, "ticket has an active run"));

  const [toast] = useToastStore.getState().toasts;
  expect(toast.tone).toBe("error");
  expect(toast.title).toBe("Delete ticket failed");
  expect(toast.message).toBe("ticket has an active run");
});

it("falls back to the status when the server sends no detail", () => {
  expect(describeError(new ApiError(500, ""))).toBe("Request failed (500)");
});

it("describes a thrown non-error rather than rendering nothing", () => {
  expect(describeError(undefined)).toBe("Unexpected error");
  expect(describeError("offline")).toBe("offline");
});

it("S4.2/S4.6 — refreshes a repeat of the same failure in place rather than re-raising it", () => {
  const first = toastActionFailed("Start run", new Error("boom"));
  const firstRevision = useToastStore.getState().toasts[0].revision;
  const second = toastActionFailed("Start run", new Error("boom"));

  const { toasts } = useToastStore.getState();
  expect(toasts).toHaveLength(1);
  // Rewritten for this ticket. It used to assert a NEW id, because a new id was
  // how the auto-dismiss timer got restarted — and a new id is also how the DOM
  // node gets remounted out from under a pointer mid-selection. `revision` now
  // carries "the failure is still current" (ToastHost.test.tsx pins the node
  // identity, and useAutoDismiss keys its deadline on it), so the id can stay.
  expect(second).toBe(first);
  expect(toasts[0].id).toBe(first);
  expect(toasts[0].revision).toBeGreaterThan(firstRevision);
});

it("S4.2 — the refresh keeps the toast's place in the stack and takes the new duration", () => {
  const first = useToastStore.getState().push({ title: "Oldest", message: "a" });
  useToastStore.getState().push({ title: "Newest", message: "b" });

  useToastStore.getState().push({ title: "Oldest", message: "a", duration: 1234 });

  const toasts = useToastStore.getState().toasts;
  expect(toasts.map((t) => t.title)).toEqual(["Oldest", "Newest"]);
  expect(toasts[0].id).toBe(first);
  expect(toasts[0].duration).toBe(1234);
});

it("S4.1 — revision is monotonic and deterministic, never a clock or a random", () => {
  const dateNow = jest.spyOn(Date, "now");
  const random = jest.spyOn(Math, "random");
  try {
    useToastStore.getState().push({ title: "One", message: "a" });
    const one = useToastStore.getState().toasts[0].revision;
    useToastStore.getState().push({ title: "Two", message: "b" });
    const two = useToastStore.getState().toasts[1].revision;

    expect(Number.isInteger(one)).toBe(true);
    expect(two).toBeGreaterThan(one);
    expect(dateNow).not.toHaveBeenCalled();
    expect(random).not.toHaveBeenCalled();
  } finally {
    dateNow.mockRestore();
    random.mockRestore();
  }
});

it("S4.2 — a push that differs in tone, title or message is a new toast, not a refresh", () => {
  const base = { tone: "error" as const, title: "Start run failed", message: "boom" };
  const id = useToastStore.getState().push(base);

  const byTone = useToastStore.getState().push({ ...base, tone: "warning" });
  const byTitle = useToastStore.getState().push({ ...base, title: "Stop run failed" });
  const byMessage = useToastStore.getState().push({ ...base, message: "boom " });

  expect(new Set([id, byTone, byTitle, byMessage]).size).toBe(4);
  expect(useToastStore.getState().toasts).toHaveLength(4);
});

describe("S2 — how long an error toast stays up", () => {
  it("S2.1/S2.2 — an error is sticky by default", () => {
    toastActionFailed("Delete session", new ApiError(409, "a path the operator needs"));

    expect(useToastStore.getState().toasts[0].duration).toBe(0);
  });

  it("S2.1 — the other three tones keep the durations they had", () => {
    const store = useToastStore.getState();
    store.push({ tone: "warning", title: "Warning" });
    store.push({ tone: "success", title: "Success" });
    store.push({ tone: "info", title: "Info" });

    expect(
      Object.fromEntries(useToastStore.getState().toasts.map((t) => [t.tone, t.duration])),
    ).toEqual({ warning: 7000, success: 4000, info: 5000 });
  });

  it("S2.3 — a caller can still ask for a bounded one", () => {
    toastActionFailed("Load tickets", new ApiError(503, "database is locked"), { duration: 9000 });

    expect(useToastStore.getState().toasts[0].duration).toBe(9000);
  });

  it("S2.5 — an explicit duration wins over the default, including an explicit zero", () => {
    const store = useToastStore.getState();
    store.push({ tone: "info", title: "Sticky info", duration: 0 });
    store.push({ tone: "error", title: "Bounded error", duration: 9000 });

    const toasts = useToastStore.getState().toasts;
    expect(toasts.map((t) => t.duration)).toEqual([0, 9000]);
  });
});

it("S4.5 — keeps distinct failures side by side, capped at four", () => {
  for (const n of [1, 2, 3, 4, 5]) {
    toastActionFailed(`Action ${n}`, new Error("boom"));
  }

  const titles = useToastStore.getState().toasts.map((t) => t.title);
  expect(titles).toEqual(["Action 2 failed", "Action 3 failed", "Action 4 failed", "Action 5 failed"]);
});

it("dismisses only the toast asked for", () => {
  const keep = useToastStore.getState().push({ title: "Keep" });
  const drop = useToastStore.getState().push({ title: "Drop" });

  useToastStore.getState().dismiss(drop);

  expect(useToastStore.getState().toasts.map((t) => t.id)).toEqual([keep]);
});

it("S4.2/S4.5 — a refresh at the cap evicts nothing", () => {
  // The in-place update and the cap meet here. An implementation that appends
  // the refreshed copy and then slices to MAX_TOASTS keeps the right length
  // while silently dropping a DIFFERENT failure — the oldest one — and reads
  // as correct in every test that pushes fewer than four toasts.
  const ids: string[] = [];
  for (const n of [1, 2, 3, 4]) {
    ids.push(useToastStore.getState().push({ title: `Action ${n} failed`, message: `detail ${n}` }));
  }

  const refreshed = useToastStore.getState().push({ title: "Action 1 failed", message: "detail 1" });

  const toasts = useToastStore.getState().toasts;
  expect(refreshed).toBe(ids[0]);
  expect(toasts.map((t) => t.id)).toEqual(ids);
  expect(toasts.map((t) => t.title)).toEqual([
    "Action 1 failed",
    "Action 2 failed",
    "Action 3 failed",
    "Action 4 failed",
  ]);
});

it("S4.2 — a refresh bumps only its own revision", () => {
  // `revision` is what `useAutoDismiss` keys its deadline on, so bumping every
  // toast's revision on any push would restart all four deadlines whenever one
  // failure repeats — and a toast the operator is reading would get a fresh
  // clock it did not earn, or lose the pause it did.
  useToastStore.getState().push({ title: "Untouched", message: "a" });
  useToastStore.getState().push({ title: "Repeating", message: "b" });
  const before = useToastStore.getState().toasts.map((t) => t.revision);

  useToastStore.getState().push({ title: "Repeating", message: "b" });

  const after = useToastStore.getState().toasts.map((t) => t.revision);
  expect(after[0]).toBe(before[0]);
  expect(after[1]).toBeGreaterThan(before[1]);
});

it("S4.1 — a dismissed toast's id is not handed out again", () => {
  // `seq` is monotonic, so this holds by construction — asserted because the
  // in-place refresh makes ids long-lived, and a counter reset or a
  // `toasts.length`-derived id would start reusing them. A reused id lands on
  // React's key for a node the operator is pointing at.
  const first = useToastStore.getState().push({ title: "One", message: "a" });
  useToastStore.getState().dismiss(first);
  const second = useToastStore.getState().push({ title: "Two", message: "b" });

  expect(second).not.toBe(first);
});
