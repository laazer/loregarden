import { fireEvent, render, screen } from "@testing-library/react";

import { getHiveLayout } from "../../../../lib/hive/layouts";
import { HIVE_STATION_IDS } from "../../../../lib/hive/skins";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";
import { resolveSkinSprites } from "../../../../lib/hive/spriteUrls";
import { buildHiveWorld } from "../../../../lib/hive/worldModel";
import { runBody } from "../../../../test/hiveRunBodies";
import { useToastStore } from "../../../../state/toastStore";
import { HiveClockHarness } from "../../../../test/hiveClockHarness";
import { HiveCssFloor } from "../HiveCssFloor";

/**
 * lg-hive-office-2786 C7 / C9 / D3 / D7 — the officeplace floor after the LimeZu crops and
 * the 13 named cast likenesses are deleted.
 *
 * Nothing about the floor's job may change: it still says which agents are running, at
 * which station, and which station failed. What changes is that identity is carried by
 * text rather than by a face, and that no reference to a deleted asset is left behind.
 */

/**
 * `lg-hive-workplace-900` made one live run one body, so the world model takes
 * `HiveRunBody[]` rather than one ticket's `WorkflowStageView[]`. The stage the
 * nameplate shows is `stageKey`, and nobody brings crew.
 */
const STATION_AGENTS = [
  "planner",
  "research_librarian",
  "backend_implementer",
  "static_qa",
  "gatekeeper",
] as const;

/** `count` running bodies, one per station round-robin. */
const runsAcrossStations = (count: number) =>
  Array.from({ length: count }, (_, n) =>
    runBody({
      id: `run-${n}`,
      ticketId: `ticket-${n}`,
      agentId: STATION_AGENTS[n % STATION_AGENTS.length],
      stageKey: "Implementation",
    }),
  );

/** One agent per station, all running — the live maximum concurrency (5 runs). */
const FIVE_CONCURRENT_RUNS = runsAcrossStations(5);

const OFFICEPLACE_LAYOUT = getHiveLayout("officeplace");

function resetObservables(): void {
  __resetSpriteLoadFailuresForTest();
  useToastStore.getState().clear();
}

function spriteToasts(): string[] {
  return useToastStore
    .getState()
    .toasts.filter((toast) => toast.title === "Hive sprite failed to load")
    .map((toast) => toast.message);
}

/** Every `<img>`/`role=img` the floor drew, by the key HiveSprite stamps on it. */
function drawnSprites(container: HTMLElement): { key: string; src: string | null }[] {
  return [...container.querySelectorAll<HTMLElement>("[data-sprite-key]")].map((el) => ({
    key: el.dataset.spriteKey ?? "",
    src: el.getAttribute("src"),
  }));
}

describe("Hive floor — the question it answers survives the removal (C7)", () => {
  beforeEach(resetObservables);

  it("names the running agent, its status and its stage, and labels the failed station", () => {
    const model = buildHiveWorld(
      [
        runBody({ id: "run-impl", agentId: "backend_implementer", stageKey: "Implementation" }),
        runBody({ id: "run-ship", agentId: "gatekeeper", stageKey: "Review", status: "blocked" }),
      ],
      { skin: "officeplace" },
    );
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    // The running agent's nameplate: who, and what state. With the named faces gone this
    // is the only thing that distinguishes one body from another, so it is read from the
    // DOM rather than inferred. `lg-hive-workplace-900` moved the stage off the card and
    // into the body's accessible name, where the keyboard twin reads it too, so the stage
    // half of C7 is asserted there.
    const cards = [...container.querySelectorAll(".hive-css__agent-card")];
    const implCard = cards.find((card) => card.textContent?.includes("Backend Implementer"));
    expect(implCard).toBeDefined();
    expect(implCard).toHaveTextContent("Backend Implementer");
    expect(implCard).toHaveTextContent("running");

    const implBody = container.querySelector('[data-run-id="run-impl"]');
    expect(implBody?.getAttribute("aria-label")).toContain("on Implementation");

    // Which station failed, in text. The icon is gone; the label is what carried the
    // meaning all along (D3), and the station nameplate turns red beside it.
    const pill = container.querySelector(".hive-css__station-error");
    expect(pill).not.toBeNull();
    expect(pill).toHaveTextContent("HR Meeting");
    const erroredStation = pill?.closest(".hive-css__station");
    expect(erroredStation?.className).toContain("hive-css__station--error");
    expect(erroredStation?.querySelector(".hive-css__station-label")).toHaveTextContent("Front Desk");
  });

  it("renders no badge element at all inside the error pill (D3)", () => {
    // Weakness this kills: passing fallbackText="" to HiveSprite instead of rendering
    // nothing. HiveSprite's last branch emits an empty aria-hidden
    // <div class="hive-css__event-badge"> which CSS sizes 20x20 — a dead gap in the pill,
    // invisible to a "the pill still reads HR Meeting" assertion.
    const model = buildHiveWorld(
      [runBody({ id: "run-ship", agentId: "gatekeeper", stageKey: "Review", status: "blocked" })],
      { skin: "officeplace" },
    );
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    const pill = container.querySelector(".hive-css__station-error");
    expect(pill).not.toBeNull();
    expect(container.querySelectorAll(".hive-css__event-badge")).toHaveLength(0);
    expect(pill?.querySelector('[data-sprite-key="event:error"]')).toBeNull();
    // The label is still the pill's only child, so nothing was dropped with the icon.
    expect(pill).toHaveTextContent("HR Meeting");
  });

  it("draws no sprite for a deleted artifact, event, station or cast asset", () => {
    // The blocked agent is what puts an error event in the model — without it the
    // `event:` half of the assertion below has nothing to catch.
    const model = buildHiveWorld(
      [
        runBody({ id: "run-ship", agentId: "gatekeeper", stageKey: "Review", status: "blocked" }),
        ...FIVE_CONCURRENT_RUNS.slice(0, 4),
      ],
      { skin: "officeplace" },
    );
    expect(model.events.some((e) => e.kind === "error")).toBe(true);
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    // Every sprite the floor drew resolves through HIVE_SPRITE_URL_MAP; under jest each
    // resolves to the same file mock, so the assertion is on the KEYS, which name the
    // semantic asset. None of them may be an artifact, event, station or cast sprite.
    const keys = drawnSprites(container).map((s) => s.key);
    expect(keys.length).toBeGreaterThan(0);
    const forbidden = keys.filter(
      (key) =>
        key.startsWith("event:") ||
        (HIVE_STATION_IDS as readonly string[]).includes(key),
    );
    expect(forbidden).toEqual([]);
    // No flyer art either: officeplace ships scenery, so flights do not render, and the
    // two artifact crops are gone.
    expect(container.querySelectorAll(".hive-css__flyer-img")).toHaveLength(0);
  });
});

describe("Hive floor at the measured volume (C9, D4, D7)", () => {
  beforeEach(resetObservables);

  /**
   * CORRECTION to C9 and to the design artifact's "13 bodies", twice over.
   *
   * C9 read 13 off `OFFICEPLACE_CREW` (2+2+3+4+2 across the five stations), on the model
   * where one running stage brought a crew. `lg-hive-workplace-900` deleted crew: one live
   * run is one body and nobody brings colleagues, so the floor's volume is the number of
   * live runs, which the live database peaked at 8. Every body is drawn whether or not a
   * desk is free — past `layout.deskRow` a body stands at `waitingPosition` rather than
   * being dropped — so 13 is still the right volume to draw this art at, and it is reached
   * by 13 runs rather than by 5. Asserted from the layout rather than from the number, so
   * lg-hive-floor-2922 lengthening the desk row does not falsify this file.
   */
  it("draws one body per live run and seats them while the desk row lasts", () => {
    expect(OFFICEPLACE_LAYOUT.deskRow.length).toBeGreaterThan(0);

    const model = buildHiveWorld(runsAcrossStations(13), { skin: "officeplace" });

    expect(model.agents).toHaveLength(13);
    expect(model.agents.filter((agent) => agent.hasDesk)).toHaveLength(
      Math.min(13, OFFICEPLACE_LAYOUT.deskRow.length),
    );
  });

  it("draws a role portrait for every body and every static on the floor", () => {
    const model = buildHiveWorld(FIVE_CONCURRENT_RUNS, { skin: "officeplace" });
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    const sprites = resolveSkinSprites("officeplace");

    // THE DISCRIMINATOR, and it has to live here rather than in the DOM: jest's
    // moduleNameMapper maps EVERY *.png to one file mock, so a cast sprite and a role
    // portrait have byte-identical `src` attributes under test. What distinguishes them is
    // that no named character resolves at all any more, which is what sends every body
    // through withGenericFallback to its role portrait (D4).
    expect(Object.keys(sprites.character)).toEqual([]);

    const portraitUrls = new Set(Object.values(sprites.agent).filter(Boolean));
    expect(portraitUrls.size).toBeGreaterThan(0);

    // Every agent body draws an <img> whose src is the role portrait its cast resolves to —
    // not a missing marker, not the initials fallback.
    const bodies = [...container.querySelectorAll<HTMLImageElement>(".hive-css__agent-avatar")];
    expect(bodies).toHaveLength(model.agents.length);
    for (const [i, body] of bodies.entries()) {
      expect(body.tagName).toBe("IMG");
      expect(body.getAttribute("src")).toBe(sprites.agent[model.agents[i].cast]);
      expect(portraitUrls.has(body.getAttribute("src"))).toBe(true);
    }

    // The MDR statics and the receptionist fall through the same path.
    const residents = [...container.querySelectorAll<HTMLImageElement>(".hive-css__resident-sprite")];
    for (const resident of residents) {
      expect(resident.tagName).toBe("IMG");
      expect(portraitUrls.has(resident.getAttribute("src"))).toBe(true);
    }
    // Weakness this kills: an empty floor passes "every body has a portrait" vacuously.
    expect(bodies).toHaveLength(FIVE_CONCURRENT_RUNS.length);
    expect(residents.length).toBeGreaterThan(0);
  });

  it("falls back to no initials marker and no missing marker anywhere", () => {
    // HiveSprite's terminal branch is an aria-hidden <div> holding fallbackText. A body
    // reaching it means withGenericFallback handed back a null URL — the shape D4 forbids.
    const model = buildHiveWorld(FIVE_CONCURRENT_RUNS, { skin: "officeplace" });
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    expect(container.querySelectorAll(".hive-sprite-missing")).toHaveLength(0);
    for (const el of container.querySelectorAll<HTMLElement>(".hive-css__agent-avatar")) {
      expect(el.getAttribute("aria-hidden")).toBeNull();
    }
  });

  it("reports no sprite load failure and fires no toast when the floor mounts (D7)", () => {
    // THE OBSERVABLE that separates "the import was removed" from "the import is dangling
    // and 404s at runtime" — which no gate in this repository would otherwise catch, since
    // jest maps *.png to a file mock and vite-env.d.ts declares module "*.png".
    const model = buildHiveWorld(FIVE_CONCURRENT_RUNS, { skin: "officeplace" });
    render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    expect(getSpriteLoadFailures()).toEqual([]);
    expect(spriteToasts()).toEqual([]);
  });

  it("reads 'Failed to load (0)' and the no-named-cast sentence in the Alt+G panel (D6/D7)", () => {
    // End to end through the real modules: manifest -> resolveSkinSprites -> HiveCssFloor
    // -> HiveSpritePanel. The panel is the recovery destination the failure toast points
    // at, so it must agree with the floor that nothing failed, and it must say WHY there
    // are no named characters rather than reporting "0 ... legacy sprite" (D6).
    const model = buildHiveWorld(FIVE_CONCURRENT_RUNS, { skin: "officeplace" });
    render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    fireEvent.keyDown(window, { key: "g", altKey: true });

    const panel = screen.getByRole("region", { name: "Sprites" });
    expect(panel).toHaveTextContent("Failed to load (0)");
    expect(panel).toHaveTextContent(
      "This skin has no named cast — every agent is drawn as its role portrait.",
    );
    expect(panel).not.toHaveTextContent("0 characters use their legacy sprite");
    expect(getSpriteLoadFailures()).toEqual([]);
    expect(spriteToasts()).toEqual([]);
  });
});
