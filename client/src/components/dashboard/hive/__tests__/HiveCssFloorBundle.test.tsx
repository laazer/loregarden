import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { buildHiveWorld } from "../../../../lib/hive/worldModel";
import type { WorkflowStageView } from "../../../../api/client";
import { EMPTY_SPRITE_BUNDLE } from "../../../../lib/hive/spriteBundle";
import { resolveSkinSprites } from "../../../../lib/hive/spriteUrls";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";
import { useToastStore } from "../../../../state/toastStore";
import { HiveClockHarness } from "../../../../test/hiveClockHarness";
import { HiveCssFloor } from "../HiveCssFloor";

// The shipped bundle is empty, so the floor is given blobert's example with its one
// character, `hero`, renamed to a cast id: pam draws from the bundle, and every other
// character — their legacy PNGs deleted by lg-hive-office-2786 — draws its role portrait.
jest.mock("../../../../lib/hive/spriteBundle", () => {
  const fs = jest.requireActual("node:fs");
  const path = jest.requireActual("node:path");
  const actual = jest.requireActual("../../../../lib/hive/spriteBundle");
  const { parseSpriteBundle } = jest.requireActual("../../../../lib/hive/spriteBundle/parse");
  const manifestPath = path.resolve(__dirname, "../../../../lib/hive/spriteBundle/contract/example/manifest.json");
  const raw = JSON.parse(fs.readFileSync(manifestPath, "utf-8"));
  raw.characters[0].id = "pam";
  const bundle = parseSpriteBundle(raw, {
    "hero/canonical.png": "/assets/hero/canonical.png",
    "hero/walk.png": "/assets/hero/walk.png",
    "folder/canonical.png": "/assets/folder/canonical.png",
  });
  return {
    ...actual,
    HIVE_SPRITE_BUNDLE: bundle,
    bundleCharacterFor: (id: string, b = bundle) => actual.bundleCharacterFor(id, b),
  };
});

// backend_implementer puts jim, pam and dwight on the floor as one crew.
const crewModel = () =>
  buildHiveWorld(
    [
      {
        key: "impl",
        name: "Implementation",
        agent_id: "backend_implementer",
        status: "running",
        skill_name: "",
        optional: false,
        note: "",
        stage_type: "agent",
        agents: [],
      } satisfies WorkflowStageView,
    ],
    { skin: "officeplace" },
  );

const RealImage = window.Image;

function stubSheetProbe(outcome: "error" | "load") {
  class ProbeImage {
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    naturalWidth = 240;
    naturalHeight = 504;
    set src(_url: string) {
      queueMicrotask(() => (outcome === "error" ? this.onerror?.() : this.onload?.()));
    }
  }
  window.Image = ProbeImage as unknown as typeof Image;
}

describe("HiveCssFloor with a bundle character (R6, R4, D1/D4)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
    useToastStore.getState().clear();
  });

  afterEach(() => {
    window.Image = RealImage;
  });

  it("draws pam from the bundle sheet and dwight from its role portrait", () => {
    const { container } = render(<HiveCssFloor model={crewModel()} />, { wrapper: HiveClockHarness });

    expect(container.querySelector('[data-sprite-key="pam"] [data-sprite-kind="bundle"]')).not.toBeNull();
    expect(container.querySelector('img[data-sprite-key="pam"]')).toBeNull();

    // dwight's legacy PNG is deleted, so no named sprite resolves for him at all and
    // withGenericFallback hands back the skin's role portrait (D4).
    const sprites = resolveSkinSprites("officeplace", EMPTY_SPRITE_BUNDLE);
    expect(sprites.character.dwight).toBeUndefined();
    const dwight = container.querySelector('img[data-sprite-key="dwight"]');
    expect(dwight).not.toBeNull();
    expect(Object.values(sprites.agent)).toContain(dwight?.getAttribute("src"));
  });

  it("places the standing cell once the sheet loads: idle south frame 0 of a 240x504 sheet", async () => {
    stubSheetProbe("load");
    const { container } = render(<HiveCssFloor model={crewModel()} />, { wrapper: HiveClockHarness });
    const cell = container.querySelector<HTMLElement>('[data-sprite-key="pam"] [data-sprite-kind="bundle"]')!;

    await waitFor(() => expect(cell.style.backgroundImage).toContain("/assets/hero/canonical.png"));
    expect(cell.style.backgroundSize).toBe("200% 300%");
    expect(cell.style.backgroundPosition).toBe("0% 50%");
    expect(cell.style.transform).toBe("");
  });

  it("steps a failed sheet down to the legacy PNG, then initials, keeping the figure and its card (D1/D4)", async () => {
    stubSheetProbe("error");
    const { container } = render(<HiveCssFloor model={crewModel()} />, { wrapper: HiveClockHarness });
    const agents = container.querySelectorAll(".hive-css__agent").length;
    const cards = container.querySelectorAll(".hive-css__agent-card").length;

    const legacyImg = await waitFor(() => {
      const img = container.querySelector<HTMLImageElement>('img[data-sprite-key="pam"]');
      expect(img).not.toBeNull();
      return img!;
    });
    expect(legacyImg.className).toBe("hive-css__agent-avatar");
    expect(getSpriteLoadFailures()).toEqual([{ key: "pam", url: "/assets/hero/canonical.png" }]);

    act(() => {
      fireEvent.error(legacyImg);
    });
    const initials = container.querySelector('[data-sprite-key="pam"]');
    expect(initials?.tagName).toBe("DIV");
    expect(initials?.className).toBe("hive-css__agent-avatar");
    expect(initials?.querySelector("img")).toBeNull();
    expect(container.querySelector(".hive-sprite-missing")).toBeNull();

    expect(container.querySelectorAll(".hive-css__agent")).toHaveLength(agents);
    expect(container.querySelectorAll(".hive-css__agent-card")).toHaveLength(cards);
    expect(useToastStore.getState().toasts).toHaveLength(1);
  });

  it("counts the characters still on legacy sprites in the Sprites panel", () => {
    render(<HiveCssFloor model={crewModel()} />, { wrapper: HiveClockHarness });
    fireEvent.keyDown(window, { key: "g", altKey: true });
    const panel = screen.getByRole("region", { name: "Sprites" });
    // Zero, and the sentence is still the legacy one rather than D6's: the bundle covers a
    // character here, which is exactly the case `legacyCount === 0` cannot tell from
    // "this skin has no named cast".
    expect(panel).toHaveTextContent("0 characters use their legacy sprite");
    expect(panel).not.toHaveTextContent("This skin has no named cast");
    expect(panel).toHaveTextContent("pam — 18 substitutions");
  });

  it("moves focus to the floor, never <body>, when Alt+G closes the panel around it (D10)", () => {
    const { container } = render(<HiveCssFloor model={crewModel()} />, { wrapper: HiveClockHarness });
    fireEvent.keyDown(window, { key: "g", altKey: true });
    const summary = screen.getByText(/pam — 18 substitutions/);
    summary.focus();
    expect(document.activeElement).toBe(summary);

    fireEvent.keyDown(window, { key: "g", altKey: true });

    expect(screen.queryByRole("region", { name: "Sprites" })).toBeNull();
    expect(document.activeElement).toBe(container.querySelector(".hive-css"));
  });
});
