import { fireEvent, render, screen } from "@testing-library/react";

import type { WorkflowStageView } from "../../../../api/client";
import { crewForStation } from "../../../../lib/hive/cast";
import { getHiveLayout } from "../../../../lib/hive/layouts";
import { HIVE_STATION_IDS } from "../../../../lib/hive/skins";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";
import { resolveSkinSprites } from "../../../../lib/hive/spriteUrls";
import { buildHiveWorld } from "../../../../lib/hive/worldModel";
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

const stage = (
  overrides: Partial<WorkflowStageView> & Pick<WorkflowStageView, "key" | "name" | "agent_id">,
): WorkflowStageView => ({
  status: "running",
  skill_name: "apply_patch",
  optional: false,
  note: "",
  stage_type: "agent",
  agents: [],
  ...overrides,
});

/** One agent per station, all running — the live maximum concurrency (5 runs). */
const FIVE_CONCURRENT_RUNS: WorkflowStageView[] = [
  stage({ key: "plan", name: "Plan", agent_id: "planner" }),
  stage({ key: "res", name: "Research", agent_id: "research_librarian" }),
  stage({ key: "impl", name: "Implementation", agent_id: "backend_implementer" }),
  stage({ key: "test", name: "Testing", agent_id: "static_qa" }),
  stage({ key: "ship", name: "Review", agent_id: "gatekeeper" }),
];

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
        stage({ key: "impl", name: "Implementation", agent_id: "backend_implementer" }),
        stage({ key: "ship", name: "Review", agent_id: "gatekeeper", status: "blocked" }),
      ],
      { skin: "officeplace" },
    );
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    // The running agent's nameplate: who, what state, which stage. With the named faces
    // gone this card is the only thing that distinguishes one body from another.
    const cards = [...container.querySelectorAll(".hive-css__agent-card")];
    const implCard = cards.find((card) => card.textContent?.includes("Backend Implementer"));
    expect(implCard).toBeDefined();
    expect(implCard).toHaveTextContent("Backend Implementer");
    expect(implCard).toHaveTextContent("Running");
    expect(implCard).toHaveTextContent("Implementation");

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
      [stage({ key: "ship", name: "Review", agent_id: "gatekeeper", status: "blocked" })],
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
    // `event:` half of the assertion below has nothing to catch. It goes FIRST: worldModel
    // seats crew bodies in stage order and stops when `layout.deskRow` runs out at six, so
    // a blocked stage listed fifth gets no body and `hasBlocked` is false.
    const model = buildHiveWorld(
      [stage({ key: "ship", name: "Review", agent_id: "gatekeeper", status: "blocked" }), ...FIVE_CONCURRENT_RUNS.slice(0, 4)],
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
   * CORRECTION to C9 and to the design artifact's "13 bodies".
   *
   * The crew demand IS 13 — `OFFICEPLACE_CREW` sums to 2+2+3+4+2 across the five stations,
   * and five concurrent runs ask for all of them. But `worldModel` seats a body only while
   * `layout.deskRow` lasts, and `OFFICEPLACE_DESKS` holds SIX desks, so the floor draws six
   * agent bodies and stops. ui-design recorded the two ceilings as coincident at 13; they
   * are not, and the smaller one is the floor's. Asserted from the layout rather than from
   * the number, so lg-hive-floor-2922 lengthening the desk row does not falsify this file.
   */
  it("asks for 13 crew bodies and seats every desk the layout has", () => {
    const demanded = HIVE_STATION_IDS.reduce(
      (sum, id) => sum + (crewForStation("officeplace", id)?.length ?? 0),
      0,
    );
    expect(demanded).toBe(13);
    expect(OFFICEPLACE_LAYOUT.deskRow.length).toBeGreaterThan(0);

    const model = buildHiveWorld(FIVE_CONCURRENT_RUNS, { skin: "officeplace" });
    expect(model.agents).toHaveLength(Math.min(demanded, OFFICEPLACE_LAYOUT.deskRow.length));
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
    expect(bodies.length + residents.length).toBeGreaterThanOrEqual(
      OFFICEPLACE_LAYOUT.deskRow.length,
    );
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
