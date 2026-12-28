/**
 * The Floor's test harness, and with it the DOM contract its tests read.
 *
 * `lg-hive-workplace-900`. The view's data boundary is `useQueueStatus()` —
 * one app-wide subscription mounted in `App.tsx` above the layout — so that is
 * what these tests control, the same way `AppSidebarRunning.test.tsx` does.
 * Nothing else is mocked: the real world model, the real desk allocation, the
 * real floor renderer and the real list all run.
 *
 * ## The DOM contract
 *
 * | What | How a test finds it |
 * |---|---|
 * | the view | `data-testid="machine-floor"` |
 * | the office | `data-testid="machine-floor-scene"`, `--stale` when dimmed |
 * | the summary line | `data-testid="floor-summary"` |
 * | the awaiting jump | `data-testid="floor-awaiting-jump"` |
 * | the list | `data-testid="floor-list"` (a `<ul>`) |
 * | a row | `data-testid="floor-row"`, `data-run-id` |
 * | a row's activity (its status tag) | `data-testid="floor-row-activity"` |
 * | a character | `data-testid="floor-character"`, `data-run-id` |
 * | a character's activity | `data-testid="floor-character-activity"` |
 * | the unknown badge | `data-testid="floor-unknown-badge"` |
 * | the stale badge | `data-testid="floor-stale-badge"` |
 * | a debug reading | `data-testid="hive-debug-reading"`, `data-reading` |
 *
 * **Why the row's third tag is its activity field.** R12 allows a row exactly
 * four visible text fields (label + agent + stage + status) and R21 wants the
 * unknown/stale/idle reading visible on the row. A fifth field would break the
 * first; so the status tag *is* the activity field, and R21's three renderings
 * are three (text, className) pairs on it. The character carries its own
 * activity line, which is what R19-c reads.
 */

import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { MachineFloorView } from "../MachineFloorView";
import type { ActiveRun } from "../../../lib/queueSocket";
import { useQueueStatus, type QueueStatusValue } from "../../../state/QueueStatusContext";

/** A fixed instant, so elapsed and staleness are never the wall clock's. */
export const NOW = Date.parse("2026-11-27T12:00:00Z");

/**
 * Pin `Date.now()` to `NOW` for every test that imports this harness.
 *
 * `ago()` below builds its stamps relative to `NOW`, and the view reads the
 * clock to decide liveness: left on the wall clock, "30 seconds ago" would be
 * live this morning and six hours stale tomorrow. A spy on `Date.now` rather
 * than fake timers, so `userEvent`'s own `setTimeout` still runs; the files
 * that need the clock to *move* install fake timers at `NOW` on top of it.
 */
let pinnedClock: jest.SpyInstance<number, []> | null = null;
let clockOffsetMs = 0;

beforeEach(() => {
  clockOffsetMs = 0;
  pinnedClock = jest.spyOn(Date, "now").mockImplementation(() => NOW + clockOffsetMs);
});

afterEach(() => {
  pinnedClock?.mockRestore();
  pinnedClock = null;
  clockOffsetMs = 0;
});

/**
 * Move the pinned clock to `NOW + atMs`.
 *
 * `lg-hive-office-3540`: the floor's bodies take their position from
 * `HiveClockProvider`'s scene time, and `MachineFloorView` mounts that provider with
 * no `clock` prop (MachineFloorView.tsx:252), so scene time is a function of
 * `Date.now()` — the value pinned above. A test that pumps rAF frames without also
 * moving this advances no walk. Call it from the frame pump and nowhere else:
 * `beforeEach` re-pins to `NOW`, so `ago()` and every staleness reading still start
 * from the same instant in every test.
 */
export function advanceClockTo(atMs: number): void {
  clockOffsetMs = atMs;
}

export function ago(ms: number): string {
  return new Date(NOW - ms).toISOString();
}

export function activeRun(overrides: Partial<ActiveRun> = {}): ActiveRun {
  return {
    run_id: "run-1",
    ticket_id: "ticket-1",
    ticket_title: "Hive: a workspace-level view",
    ticket_code: "LG-900",
    workspace_name: "loregarden",
    workspace_slug: "loregarden",
    agent_name: "backend_implementer",
    stage_key: "implement",
    slot_number: 1,
    elapsed_seconds: 252,
    status: "running",
    agent_id: "backend_implementer",
    assigned_at: ago(252_000),
    last_seen_at: ago(30_000),
    ...overrides,
  } as ActiveRun;
}

/** `count` distinct runs, spread over three workspaces, all running and live. */
export function activeRuns(count: number): ActiveRun[] {
  const workspaces = ["loregarden", "blobert", "lore-eden", "loremaker"];
  return Array.from({ length: count }, (_, n) =>
    activeRun({
      run_id: `run-${n}`,
      ticket_id: `ticket-${n}`,
      ticket_title: `Ticket number ${n}`,
      workspace_name: workspaces[n % workspaces.length],
      workspace_slug: workspaces[n % workspaces.length],
      agent_name: `agent_${n}`,
      stage_key: n % 2 === 0 ? "implement" : "verify",
      slot_number: n + 1,
      elapsed_seconds: 60 * (n + 1),
      assigned_at: ago(60_000 * (n + 1)),
      last_seen_at: ago(20_000),
    }),
  );
}

export type QueueOverrides = Partial<QueueStatusValue>;

const mockQueueStatus = useQueueStatus as jest.MockedFunction<typeof useQueueStatus>;

/** Point `useQueueStatus()` at a feed state. */
export function queue(value: QueueOverrides): void {
  mockQueueStatus.mockReturnValue({
    activeRuns: [],
    queuedRuns: [],
    lanes: [],
    workspaces: [],
    workspacesLoading: false,
    estimatedClearSeconds: null,
    estimatedWaitSeconds: null,
    isWebSocket: true,
    loading: false,
    error: null,
    onQueueEvent: () => () => {},
    ...value,
  } as QueueStatusValue);
}

/**
 * Render the Floor, with a `rerender()` that takes no argument.
 *
 * React Testing Library's own `rerender` renders whatever it is handed, and
 * handing it `undefined` unmounts the tree — which is why every call site
 * writes `rerender(undefined as never)`. Here the argument is ignored and the
 * same tree is rebuilt, which is what a re-render over a changed feed means. A
 * fresh element each time on purpose: React bails out of re-rendering children
 * whose element is referentially identical.
 */
export function renderFloor() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const build = () => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <MachineFloorView />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const result = render(build());
  return { ...result, rerender: (_ignored?: unknown) => result.rerender(build()) };
}

/** The view's own subtree, so the page's topbar controls are out of scope. */
export function floor(container: HTMLElement): HTMLElement {
  const view = container.querySelector<HTMLElement>('[data-testid="machine-floor"]');
  if (!view) throw new Error('no [data-testid="machine-floor"] in the render');
  return view;
}

export function rows(container: HTMLElement): HTMLElement[] {
  return [...floor(container).querySelectorAll<HTMLElement>('[data-testid="floor-row"]')];
}

export function characters(container: HTMLElement): HTMLElement[] {
  return [...floor(container).querySelectorAll<HTMLElement>('[data-testid="floor-character"]')];
}

export function rowFor(container: HTMLElement, runId: string): HTMLElement {
  const row = rows(container).find((el) => el.dataset.runId === runId);
  if (!row) throw new Error(`no row for ${runId}`);
  return row;
}

export function characterFor(container: HTMLElement, runId: string): HTMLElement {
  const character = characters(container).find((el) => el.dataset.runId === runId);
  if (!character) throw new Error(`no character for ${runId}`);
  return character;
}
