import fs from "node:fs";
import path from "node:path";

import { ApiError } from "../../api/client";
import * as toastStoreModule from "../toastStore";
import { describeError, pushToast, releaseToast, toastActionFailed, useToastStore } from "../toastStore";

const store = () => useToastStore.getState();
const toasts = () => useToastStore.getState().toasts;
const ids = () => toasts().map((t) => t.id);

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

it("S2 — refreshes a repeat of the same failure in place rather than re-raising it", () => {
  toastActionFailed("Start run", new Error("boom"));
  // Read from the STORE, not from `push`'s return value. Since lg-external-
  // harness-1209 that return value is a per-call CLAIM id, so `second === first`
  // is false by construction and asserting it would pin nothing: the toast's
  // identity is `toasts[0].id` and that is what must survive a repeat.
  const firstId = toasts()[0].id;
  const firstRevision = toasts()[0].revision;

  toastActionFailed("Start run", new Error("boom"));

  expect(toasts()).toHaveLength(1);
  expect(toasts()[0].id).toBe(firstId);
  expect(toasts()[0].revision).toBeGreaterThan(firstRevision);
});

it("S2 — the refresh keeps the toast's place in the stack and takes the new duration", () => {
  store().push({ title: "Oldest", message: "a" });
  store().push({ title: "Newest", message: "b" });
  const [oldestId, newestId] = ids();

  store().push({ title: "Oldest", message: "a", duration: 1234 });

  expect(toasts().map((t) => t.title)).toEqual(["Oldest", "Newest"]);
  expect(ids()).toEqual([oldestId, newestId]);
  expect(toasts()[0].duration).toBe(1234);
});

it("S14 — revision is monotonic and deterministic, never a clock or a random", () => {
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

it("S14 — a claim id comes from the same monotonic seq, not a clock or a random", () => {
  // The claim is the third thing minted from `seq` (after the toast id and
  // `revision`), and it has to be as deterministic as those two: the suite runs
  // under fake timers and asserts exact arithmetic on `revision`.
  const dateNow = jest.spyOn(Date, "now");
  const random = jest.spyOn(Math, "random");
  try {
    const first = store().push({ tone: "info", title: "Preparing", duration: 0 });
    const second = store().push({ tone: "info", title: "Preparing", duration: 0 });

    expect(typeof first).toBe("string");
    expect(first).not.toBe(second);
    expect(dateNow).not.toHaveBeenCalled();
    expect(random).not.toHaveBeenCalled();
  } finally {
    dateNow.mockRestore();
    random.mockRestore();
  }
});

it("S2 — a push that differs in tone, title or message is a new toast, not a refresh", () => {
  // Rewritten for lg-external-harness-1209: the four claim ids are distinct for
  // every push, deduped or not, so a set over them has size 4 even if the
  // dedupe key were narrowed to ignore `tone` or `message`. The oracle is the
  // set of TOAST ids in the store, which does collapse under a narrowed key.
  const base = { tone: "error" as const, title: "Start run failed", message: "boom" };
  store().push(base);
  store().push({ ...base, tone: "warning" });
  store().push({ ...base, title: "Stop run failed" });
  store().push({ ...base, message: "boom " });

  expect(toasts()).toHaveLength(4);
  expect(new Set(ids()).size).toBe(4);
  expect(toasts().map((t) => [t.tone, t.title, t.message])).toEqual([
    ["error", "Start run failed", "boom"],
    ["warning", "Start run failed", "boom"],
    ["error", "Stop run failed", "boom"],
    ["error", "Start run failed", "boom "],
  ]);
});

describe("S2 — how long an error toast stays up", () => {
  it("S2.1/S2.2 — an error is sticky by default", () => {
    toastActionFailed("Delete session", new ApiError(409, "a path the operator needs"));

    expect(useToastStore.getState().toasts[0].duration).toBe(0);
  });

  it("S2.1 — the other three tones keep the durations they had", () => {
    const state = useToastStore.getState();
    state.push({ tone: "warning", title: "Warning" });
    state.push({ tone: "success", title: "Success" });
    state.push({ tone: "info", title: "Info" });

    expect(
      Object.fromEntries(useToastStore.getState().toasts.map((t) => [t.tone, t.duration])),
    ).toEqual({ warning: 7000, success: 4000, info: 5000 });
  });

  it("S2.3 — a caller can still ask for a bounded one", () => {
    toastActionFailed("Load tickets", new ApiError(503, "database is locked"), { duration: 9000 });

    expect(useToastStore.getState().toasts[0].duration).toBe(9000);
  });

  it("S2.5 — an explicit duration wins over the default, including an explicit zero", () => {
    const state = useToastStore.getState();
    state.push({ tone: "info", title: "Sticky info", duration: 0 });
    state.push({ tone: "error", title: "Bounded error", duration: 9000 });

    const durations = useToastStore.getState().toasts;
    expect(durations.map((t) => t.duration)).toEqual([0, 9000]);
  });
});

it("S8 — keeps distinct failures side by side, capped at four", () => {
  for (const n of [1, 2, 3, 4, 5]) {
    toastActionFailed(`Action ${n}`, new Error("boom"));
  }

  const titles = useToastStore.getState().toasts.map((t) => t.title);
  expect(titles).toEqual(["Action 2 failed", "Action 3 failed", "Action 4 failed", "Action 5 failed"]);
});

it("S6 — dismisses only the toast asked for", () => {
  store().push({ title: "Keep" });
  store().push({ title: "Drop" });
  const [keep, drop] = ids();

  store().dismiss(drop);

  expect(ids()).toEqual([keep]);
});

it("S8 — a refresh at the cap evicts nothing", () => {
  // The in-place update and the cap meet here. An implementation that appends
  // the refreshed copy and then slices to MAX_TOASTS keeps the right length
  // while silently dropping a DIFFERENT failure — the oldest one — and reads
  // as correct in every test that pushes fewer than four toasts.
  for (const n of [1, 2, 3, 4]) {
    store().push({ title: `Action ${n} failed`, message: `detail ${n}` });
  }
  const before = ids();

  store().push({ title: "Action 1 failed", message: "detail 1" });

  expect(ids()).toEqual(before);
  expect(toasts().map((t) => t.title)).toEqual([
    "Action 1 failed",
    "Action 2 failed",
    "Action 3 failed",
    "Action 4 failed",
  ]);
});

it("S2 — a refresh bumps only its own revision", () => {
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

it("S14 — a dismissed toast's id is not handed out again", () => {
  // `seq` is monotonic, so this holds by construction — asserted because the
  // in-place refresh makes ids long-lived, and a counter reset or a
  // `toasts.length`-derived id would start reusing them. A reused id lands on
  // React's key for a node the operator is pointing at.
  //
  // Read from the store: `push`'s return value is a claim id now, and claim ids
  // are distinct for every call, so comparing two of them would pass even if
  // the toast ids were being recycled.
  store().push({ title: "One", message: "a" });
  const firstId = toasts()[0].id;
  store().dismiss(firstId);
  store().push({ title: "Two", message: "b" });

  expect(toasts()[0].id).not.toBe(firstId);
});

describe("the sticky in-flight claim (lg-external-harness-1209)", () => {
  const IN_FLIGHT = {
    tone: "info" as const,
    title: "Preparing terminal command",
    duration: 0,
  };

  it("S1 — every push mints its own claim, including one that dedupes onto a live toast", () => {
    // The defect's first half, exactly as filed: two overlapping pushes of the
    // same in-flight toast used to hand both callers the SAME string, so the
    // first to settle retracted the second's indicator.
    const a = pushToast({ ...IN_FLIGHT });
    const b = pushToast({ ...IN_FLIGHT });

    expect(typeof a).toBe("string");
    expect(a).not.toBe(b);
    expect(toasts()).toHaveLength(1);
  });

  it("S3 — a release drops one claim and removes the toast only when the last one goes", () => {
    // The defect's second half, and the fix. Written as `release(a)` and not
    // `dismiss(a)`: `a` is a claim id, `dismiss` takes a toast id, so the
    // literal `dismiss(a)` would be a no-op on an unknown id and this test
    // would pass for the wrong reason.
    const a = store().push({ ...IN_FLIGHT });
    const b = store().push({ ...IN_FLIGHT });
    const toastId = toasts()[0].id;

    store().release(a);

    expect(toasts()).toHaveLength(1);
    expect(toasts()[0].id).toBe(toastId);

    store().release(b);

    expect(toasts()).toHaveLength(0);
  });

  it("S9 — releaseToast is the module-level route to the same thing", () => {
    const a = pushToast({ ...IN_FLIGHT });
    const b = pushToast({ ...IN_FLIGHT });

    releaseToast(a);
    expect(toasts()).toHaveLength(1);

    releaseToast(b);
    expect(toasts()).toHaveLength(0);
  });

  it("S4 — a release is idempotent and cannot take a claim it already gave up", () => {
    // A refcount would not have this: two decrements from one caller would take
    // the count to zero and remove the toast the other caller is still waiting
    // on. Distinct claim ids make it true by construction, which is the reason
    // claim ids were chosen over a count — so it is pinned, not assumed.
    const a = store().push({ ...IN_FLIGHT });
    store().push({ ...IN_FLIGHT });

    store().release(a);
    store().release(a);
    store().release(a);

    expect(toasts()).toHaveLength(1);
  });

  it("S5 — an unknown claim is a silent no-op", () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    const error = jest.spyOn(console, "error").mockImplementation(() => {});
    try {
      const live = store().push({ ...IN_FLIGHT });
      const elsewhere = store().push({ tone: "error", title: "Elsewhere" });
      const before = ids();

      // Never minted, and empty — neither names a claim on anything.
      store().release("claim-never-minted");
      store().release("");
      expect(ids()).toEqual(before);

      // A claim on ANOTHER toast takes that toast and nothing else: a release
      // that searched by claim count rather than by claim identity would take
      // whichever toast it reached first.
      store().release(elsewhere);
      expect(toasts().map((t) => t.title)).toEqual(["Preparing terminal command"]);

      // Already released, so now unknown.
      store().release(elsewhere);
      expect(toasts()).toHaveLength(1);

      store().release(live);
      expect(toasts()).toHaveLength(0);
      expect(warn).not.toHaveBeenCalled();
      expect(error).not.toHaveBeenCalled();
    } finally {
      warn.mockRestore();
      error.mockRestore();
    }
  });

  it("S6/UX7 — the operator's route stays unconditional with live claims outstanding", () => {
    // `ToastHost` binds one `dismiss` for both the close button and the
    // auto-dismiss deadline. If `dismiss` were made to consult a claim set, a
    // twice-raised failure would need two close presses — a WCAG 2.2.1
    // regression on the ticket that exists to satisfy 2.2.1.
    store().push({ ...IN_FLIGHT });
    store().push({ ...IN_FLIGHT });

    store().dismiss(toasts()[0].id);

    expect(toasts()).toHaveLength(0);
  });

  it("S7/UX7 — a release after the operator dismissed does not resurrect the toast", () => {
    const a = store().push({ ...IN_FLIGHT });
    store().dismiss(toasts()[0].id);

    store().release(a);

    expect(toasts()).toEqual([]);
  });

  it("S7 — a release after clear() does not resurrect the toast", () => {
    const a = store().push({ ...IN_FLIGHT });
    store().clear();

    store().release(a);

    expect(toasts()).toEqual([]);
  });

  it("S7/S8/UX9 — a claimed toast is still evictable, and the stale claim's release is a no-op", () => {
    // Live claims buy no exemption from the cap, matching lg-external-harness-
    // 1203 UX14's refusal to exempt the toast under the pointer. The operator-
    // visible consequence is accepted: under a burst of four newer toasts the
    // in-flight indicator can vanish before the action settles.
    const a = store().push({ ...IN_FLIGHT });
    for (const n of [1, 2, 3, 4]) {
      store().push({ tone: "error", title: `Action ${n} failed`, message: `detail ${n}` });
    }
    expect(toasts().map((t) => t.title)).toEqual([
      "Action 1 failed",
      "Action 2 failed",
      "Action 3 failed",
      "Action 4 failed",
    ]);
    const after = ids();

    store().release(a);

    expect(ids()).toEqual(after);
  });

  it("UX8 — a release never takes a stranger's toast", () => {
    // The sequence an identity-blind refcount gets wrong: A pushes, the
    // operator closes that toast, B pushes an IDENTICAL one and gets a fresh
    // toast with one claim, then A settles. A decrement would take B's.
    const a = store().push({ ...IN_FLIGHT });
    const firstToastId = toasts()[0].id;
    store().dismiss(firstToastId);

    store().push({ ...IN_FLIGHT });
    const secondToastId = toasts()[0].id;
    expect(secondToastId).not.toBe(firstToastId);

    store().release(a);

    expect(toasts()).toHaveLength(1);
    expect(toasts()[0].id).toBe(secondToastId);
  });

  it("UX5/UX6 — an overlapping push changes nothing the operator can see", () => {
    // No "(2)", no counter, no claim count in the text: those three fields ARE
    // the dedupe key, so changing them would split the twin and put the second
    // toast back on screen. The unchanged id AND index are what make
    // `AnimatePresence` play neither an exit nor an enter.
    store().push({ ...IN_FLIGHT, message: "bringing its worktree up to its target branch." });
    const before = toasts()[0];

    store().push({ ...IN_FLIGHT, message: "bringing its worktree up to its target branch." });

    const list = toasts();
    expect(list).toHaveLength(1);
    expect(list[0].id).toBe(before.id);
    expect(list.indexOf(list[0])).toBe(0);
    expect([list[0].tone, list[0].title, list[0].message]).toEqual([
      before.tone,
      before.title,
      before.message,
    ]);
  });

  it("UX3 — four tickets' byte-identical preparing toasts are one toast with four claims", () => {
    // Measured on the live database (1595 tickets, 2026-10-16): 1531 carry no
    // `branch`, so `movingTree` renders the literal "its worktree", and the
    // preparing message names only the stage. 845 open tickets at `triage`
    // therefore produce the same tone/title/message triple — the collision is
    // board-wide, not one double-clicked ticket. `MAX_TOASTS = 4` is the stack
    // size it happens inside.
    const preparing = {
      ...IN_FLIGHT,
      message: "Preparing terminal command for Triage — bringing its worktree up to its target branch.",
    };
    const claims = [1, 2, 3, 4].map(() => store().push({ ...preparing }));

    expect(new Set(claims).size).toBe(4);
    expect(toasts()).toHaveLength(1);
    const toastId = toasts()[0].id;

    for (const claim of claims.slice(0, 3)) {
      store().release(claim);
      expect(toasts()).toHaveLength(1);
      expect(toasts()[0].id).toBe(toastId);
    }

    store().release(claims[3]);
    expect(toasts()).toHaveLength(0);
  });
});

describe("S9 — the two vocabularies are named", () => {
  const SRC = path.resolve(__dirname, "..", "..");

  it("exports releaseToast and no longer exports dismissToast", () => {
    const exported = toastStoreModule as unknown as Record<string, unknown>;

    expect(typeof exported.releaseToast).toBe("function");
    // No alias and no deprecation shim: the compatibility posture is
    // `internal`, so the one caller is migrated in the same change.
    expect(Object.keys(exported)).not.toContain("dismissToast");
  });

  it("has no production call site left calling dismissToast", () => {
    const offenders: string[] = [];
    const walk = (dir: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          if (entry.name !== "__tests__" && entry.name !== "test") walk(full);
          continue;
        }
        if (!/\.tsx?$/.test(entry.name)) continue;
        if (fs.readFileSync(full, "utf8").includes("dismissToast")) {
          offenders.push(path.relative(SRC, full));
        }
      }
    };
    walk(SRC);

    expect(offenders).toEqual([]);
  });
});
