/**
 * lg-hive-office-2786 **C8** — the action the Hive floor leads to, after the art is gone.
 *
 * Spec artifact `21ae0b79` **R9**. C8's original five controls were written against
 * `components/dashboard/HiveSimulationPanel.tsx`; sibling lg-hive-workplace-71 (#1589,
 * `d8733cb077`) deleted that component, so four of them no longer exist and
 * `HiveFloorControls.test.tsx` — which had never compiled — was removed rather than
 * patched. This file is its replacement, written against the surface that ships.
 *
 * **Why the real view and not `HiveCssFloor` bare.** C8's claim is "on the shipped
 * surface", and `HiveCssFloor` mounts from exactly one place in the product:
 * `MachineFloorView`. `floorHarness` controls `useQueueStatus()` and nothing else — the
 * real world model, the real desk allocation, the real floor renderer and the real list
 * all run — so a control that only works against a hand-built model fails here.
 *
 * The four controls, each asserted **operable** rather than merely present:
 *
 * | Control | What "operable" means here |
 * |---|---|
 * | the `N awaiting you` jump | disabled at zero; moves focus to the *first inbox-opening* row |
 * | the floor list rows | the tab stops, in feed order; the bodies deliberately are not |
 * | activating a body | fires on click, on Enter and on Space — and on nothing else |
 * | Alt+G | opens the Sprites panel **and** closes it |
 *
 * Each case also carries the art-removal observable, because C8 is not "these controls
 * work" but "these controls work *and are independent of the deleted art*": no sprite
 * load failure is reported, no "Hive sprite failed to load" toast fires, and no sprite on
 * the surface names a deleted station, event, artifact or cast asset. Under jest every
 * `*.png` maps to one file mock, so `src` cannot tell a role portrait from a cast
 * likeness — the assertion is on the sprite KEY, which names the semantic asset.
 */

import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { activeRun, activeRuns, characterFor, characters, floor, queue, renderFloor, rowFor, rows } from "./floorHarness";
import { HIVE_STATION_IDS } from "../../../lib/hive/skins";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../lib/hive/spriteLoadFailures";
import { resolveSkinSprites } from "../../../lib/hive/spriteUrls";
import { navigateToTicket } from "../../../lib/useAppNavigation";
import { useToastStore } from "../../../state/toastStore";
import { useUiStore } from "../../../state/uiStore";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToTicket: jest.fn(),
}));

const mockNavigate = navigateToTicket as jest.MockedFunction<typeof navigateToTicket>;

beforeEach(() => {
  jest.clearAllMocks();
  __resetSpriteLoadFailuresForTest();
  useToastStore.getState().clear();
  useUiStore.setState({ inboxOpen: false, inboxFocusRun: null });
});

/** The art-removal observables, asserted alongside every control (D7). */
function expectNoDeletedArt(container: HTMLElement): void {
  expect(getSpriteLoadFailures()).toEqual([]);
  expect(
    useToastStore.getState().toasts.filter((t) => t.title === "Hive sprite failed to load"),
  ).toEqual([]);

  const keys = [...floor(container).querySelectorAll<HTMLElement>("[data-sprite-key]")].map(
    (el) => el.dataset.spriteKey ?? "",
  );
  // Not vacuous: the officeplace floor always draws its statics and its role portraits.
  expect(keys.length).toBeGreaterThan(0);
  const forbidden = keys.filter(
    (key) =>
      key.startsWith("event:") ||
      key.startsWith("artifact:") ||
      (HIVE_STATION_IDS as readonly string[]).includes(key),
  );
  expect(forbidden).toEqual([]);
  // No named cast resolves any more, so every figure came through withGenericFallback to
  // its role portrait. If one ever did resolve, the keys above would stop being the whole
  // story, and this is the line that says so.
  expect(Object.keys(resolveSkinSprites("officeplace").character)).toEqual([]);
  expect(floor(container).querySelectorAll(".hive-sprite-missing")).toHaveLength(0);
}

const AWAITING = {
  run_id: "run-await",
  ticket_id: "ticket-await",
  status: "awaiting_permission",
  ticket_title: "Something needs a decision",
};

describe("C8 — the 'N awaiting you' jump (R9 control 1)", () => {
  it("is disabled when nothing awaits, over a floor that is still drawing bodies", () => {
    queue({ activeRuns: activeRuns(3) });
    const { container } = renderFloor();

    const jump = floor(container).querySelector<HTMLButtonElement>(
      '[data-testid="floor-awaiting-jump"]',
    )!;
    expect(jump).toBeDisabled();
    expect(jump).toHaveTextContent("0 awaiting you");
    // The control being inert must not be the floor being empty.
    expect(characters(container)).toHaveLength(3);
    expectNoDeletedArt(container);
  });

  it("moves focus to the first row that opens the inbox, not merely to the first row", async () => {
    // BREAK PASS. `rows.current.values().next().value?.focus()` — a jump that focuses
    // whatever row is first — passes any single-awaiting-run case. Two runs, the awaiting
    // one second, is what separates the two implementations.
    queue({
      activeRuns: [
        activeRun({ run_id: "run-live", ticket_id: "ticket-live" }),
        activeRun(AWAITING),
      ],
    });
    const { container } = renderFloor();

    const jump = floor(container).querySelector<HTMLButtonElement>(
      '[data-testid="floor-awaiting-jump"]',
    )!;
    expect(jump).toBeEnabled();
    expect(jump).toHaveTextContent("1 awaiting you");

    await userEvent.click(jump);

    expect(document.activeElement).toBe(rowFor(container, "run-await"));
    expect(document.activeElement).not.toBe(rowFor(container, "run-live"));
    expectNoDeletedArt(container);
  });
});

describe("C8 — the floor list rows are the tab stops (R9 control 2)", () => {
  it("keeps every row focusable in feed order and every body out of the tab order", () => {
    queue({ activeRuns: activeRuns(4) });
    const { container } = renderFloor();

    const list = rows(container);
    expect(list).toHaveLength(4);
    expect(list.map((row) => row.dataset.runId)).toEqual(["run-0", "run-1", "run-2", "run-3"]);
    for (const row of list) {
      expect(row).not.toBeDisabled();
      expect(row.tabIndex).toBeGreaterThanOrEqual(0);
    }

    // The bodies are the declared keyboard twin of the list, not a second set of stops:
    // 4 more tab stops carrying the same names would double the floor's keyboard cost.
    const bodies = characters(container);
    expect(bodies).toHaveLength(4);
    for (const body of bodies) expect(body.tabIndex).toBe(-1);

    expectNoDeletedArt(container);
  });

  it("tabs from one row to the next without stopping on a body", async () => {
    // BREAK PASS on the case above: `tabIndex={-1}` on the body is necessary but not
    // sufficient — a focusable element the removal introduced inside the scene (a link, a
    // button around the portrait) would still sit between two rows. Walk it for real.
    queue({ activeRuns: activeRuns(2) });
    const { container } = renderFloor();

    rowFor(container, "run-0").focus();
    await userEvent.tab();

    expect(document.activeElement).toBe(rowFor(container, "run-1"));
    expectNoDeletedArt(container);
  });
});

describe("C8 — activating a body, which is now a role portrait (R9 control 3)", () => {
  it("opens the run on click", async () => {
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-42" })] });
    const { container } = renderFloor();

    await userEvent.click(characterFor(container, "r"));

    expect(mockNavigate).toHaveBeenCalledTimes(1);
    expect(mockNavigate).toHaveBeenCalledWith("ticket-42");
    expectNoDeletedArt(container);
  });

  it.each([
    ["Enter", "Enter"],
    [" ", "Space"],
  ])("opens the run once on %s", (key, code) => {
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-42" })] });
    const { container } = renderFloor();

    fireEvent.keyDown(characterFor(container, "r"), { key, code });

    expect(mockNavigate).toHaveBeenCalledTimes(1);
    expect(mockNavigate).toHaveBeenCalledWith("ticket-42");
    expectNoDeletedArt(container);
  });

  it("opens nothing on a key that is neither Enter nor Space", () => {
    // BREAK PASS. `onKeyDown={() => onActivate(agent)}` with the key test dropped passes
    // both cases above; arrowing across the floor would then open a ticket per keystroke.
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-42" })] });
    const { container } = renderFloor();

    const body = characterFor(container, "r");
    for (const key of ["a", "ArrowRight", "Escape", "Tab"]) {
      fireEvent.keyDown(body, { key });
    }

    expect(mockNavigate).not.toHaveBeenCalled();
    expectNoDeletedArt(container);
  });

  it("agrees with the row for the same run", async () => {
    // The body and its row are one control in two places; the removal changed what the
    // body is DRAWN as, and this is what says it did not change where it goes.
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-42" })] });
    const { container } = renderFloor();

    await userEvent.click(characterFor(container, "r"));
    await userEvent.click(rowFor(container, "r"));

    expect(mockNavigate).toHaveBeenCalledTimes(2);
    expect(mockNavigate.mock.calls.map((call) => call[0])).toEqual(["ticket-42", "ticket-42"]);
    expectNoDeletedArt(container);
  });
});

describe("C8 — Alt+G toggles the Sprites panel (R9 control 4)", () => {
  const panel = () => screen.queryByRole("region", { name: "Sprites" });

  it("opens the panel and closes it again", () => {
    // BREAK PASS. `setDebug(true)` instead of `setDebug((d) => !d)` passes an
    // open-only assertion; the operator would then have no way back out of the overlay.
    queue({ activeRuns: activeRuns(3) });
    const { container } = renderFloor();

    expect(panel()).toBeNull();

    fireEvent.keyDown(window, { key: "g", altKey: true });
    expect(panel()).not.toBeNull();

    fireEvent.keyDown(window, { key: "g", altKey: true });
    expect(panel()).toBeNull();

    expectNoDeletedArt(container);
  });

  it("ignores g without Alt, so typing is not a toggle", () => {
    queue({ activeRuns: activeRuns(1) });
    renderFloor();

    fireEvent.keyDown(window, { key: "g" });

    expect(panel()).toBeNull();
  });

  it("reports nothing failed and says why there is no named cast (D6/D7)", () => {
    // The panel is where the operator is sent when a sprite fails. After this removal it
    // must agree with the floor that nothing failed, and must say the skin has no named
    // cast rather than reporting "0 characters use their legacy sprite" — which would
    // read as a bundle that covers everyone.
    queue({ activeRuns: activeRuns(3) });
    const { container } = renderFloor();

    fireEvent.keyDown(window, { key: "g", altKey: true });

    const open = panel()!;
    expect(open).toHaveTextContent("Failed to load (0)");
    expect(open).toHaveTextContent(
      "This skin has no named cast — every agent is drawn as its role portrait.",
    );
    expect(open).not.toHaveTextContent("characters use their legacy sprite");
    expectNoDeletedArt(container);
  });
});

describe("C8 — the controls survive the floor's measured volume", () => {
  it("stays operable with 13 bodies, past the desk row (C9's volume, C8's claim)", async () => {
    // The removal's visible change is every body becoming a role portrait, and past
    // `layout.deskRow` a body stands rather than sits. A jump and an activation have to
    // work for a standing body too, which a 1-run case never reaches.
    queue({ activeRuns: [...activeRuns(12), activeRun(AWAITING)] });
    const { container } = renderFloor();

    expect(characters(container)).toHaveLength(13);
    expect(rows(container)).toHaveLength(13);

    await userEvent.click(
      floor(container).querySelector<HTMLButtonElement>('[data-testid="floor-awaiting-jump"]')!,
    );
    expect(document.activeElement).toBe(rowFor(container, "run-await"));

    await userEvent.click(characterFor(container, "run-11"));
    expect(mockNavigate).toHaveBeenCalledWith("ticket-11");

    expectNoDeletedArt(container);
  });
});
