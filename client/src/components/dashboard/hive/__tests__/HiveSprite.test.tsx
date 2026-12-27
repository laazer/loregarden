import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { HiveSprite } from "../HiveSprite";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";
import { useToastStore } from "../../../../state/toastStore";

describe("HiveSprite (R4, R8 D1/D4/D5/D9)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
    useToastStore.getState().clear();
  });

  it("unmounts failed legacy <img> and falls back to initials in prod (D4)", () => {
    const { container } = render(
      <HiveSprite
        spriteKey="pam"
        sprite={{ kind: "legacy", url: "/assets/pam.png" }}
        fallbackText="PM"
        isDev={false}
      />,
    );

    const img = container.querySelector("img");
    expect(img).not.toBeNull();
    fireEvent.error(img!);

    // Failed <img> must be unmounted, never hidden (no broken-image icon).
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("PM")).toBeInTheDocument();
    expect(getSpriteLoadFailures()).toEqual([{ key: "pam", url: "/assets/pam.png" }]);
  });

  it("renders the magenta missing marker in dev on failure (D5)", () => {
    const { container } = render(
      <HiveSprite
        spriteKey="pam"
        sprite={{ kind: "legacy", url: "/assets/pam.png" }}
        fallbackText="PM"
        isDev={true}
      />,
    );

    fireEvent.error(container.querySelector("img")!);

    expect(container.querySelector("img")).toBeNull();
    const marker = screen.getByRole("img", { name: "Missing sprite: pam" });
    expect(marker).toBeInTheDocument();
    expect(marker).toHaveAttribute("title", "pam failed to load: /assets/pam.png");
    expect(marker).toHaveTextContent("missing");
    expect(marker).toHaveTextContent("pam");
  });

  it("renders a bundle sheet crop with mirror transform when mirrored is true (R4)", () => {
    const { container } = render(
      <HiveSprite
        spriteKey="hero"
        sprite={{
          kind: "bundle",
          standing: {
            sheetUrl: "/assets/hero/canonical.png",
            rect: { x: 0, y: 336, w: 120, h: 168 },
            footAnchor: { x: 60, y: 167 },
            mirrored: true,
          },
          legacyUrl: "/assets/pam.png",
        }}
        fallbackText="HR"
        isDev={false}
      />,
    );

    const sheet = container.querySelector("[data-sprite-kind='bundle']");
    expect(sheet).not.toBeNull();
    expect((sheet as HTMLElement).style.transform).toContain("scaleX(-1)");
  });

  describe("a bundle sheet that fails to load (R4 sheet path)", () => {
    const RealImage = window.Image;
    const bundleSprite = {
      kind: "bundle" as const,
      standing: {
        sheetUrl: "/assets/hero/canonical.png",
        rect: { x: 0, y: 168, w: 120, h: 168 },
        footAnchor: { x: 60, y: 167 },
        mirrored: false,
      },
      legacyUrl: "/assets/pam.png",
    };

    beforeEach(() => {
      class FailingProbe {
        onload: (() => void) | null = null;
        onerror: (() => void) | null = null;
        set src(_url: string) {
          queueMicrotask(() => this.onerror?.());
        }
      }
      window.Image = FailingProbe as unknown as typeof Image;
    });

    afterEach(() => {
      window.Image = RealImage;
    });

    it("steps down to the legacy PNG in production and reports the sheet (D4)", async () => {
      const { container } = render(
        <HiveSprite spriteKey="pam" sprite={bundleSprite} fallbackText="PM" isDev={false} className="box" />,
      );
      await waitFor(() => expect(container.querySelector("img")).not.toBeNull());
      const img = container.querySelector("img")!;
      expect(img).toHaveAttribute("src", "/assets/pam.png");
      expect(img).toHaveClass("box");
      expect(container.querySelector("[data-sprite-kind='bundle']")).toBeNull();
      expect(getSpriteLoadFailures()).toEqual([{ key: "pam", url: "/assets/hero/canonical.png" }]);
      // The STATIC branch's sentence is unchanged by criterion 11, and this is the
      // call site that must keep it: R12 adds a branch for the animated cell rather
      // than rewording this one, which is true of what is drawn here. Guards the
      // mirror-image wiring defect — `fail()` passing the animated flag.
      expect(useToastStore.getState().toasts[0]!.message).toBe(
        "pam is drawn as its standing pose instead. Press Alt+G for the sprite list.",
      );
    });

    it("shows the magenta marker naming the sheet in development (D5)", async () => {
      const { container } = render(
        <HiveSprite spriteKey="pam" sprite={bundleSprite} fallbackText="PM" isDev={true} />,
      );
      const marker = await screen.findByRole("img", { name: "Missing sprite: pam" });
      expect(marker).toHaveAttribute("title", "pam failed to load: /assets/hero/canonical.png");
      expect(container.querySelector("img")).toBeNull();
      expect(container.querySelector("[data-sprite-kind='bundle']")).toBeNull();
    });
  });

  it("does not render a loading spinner or skeleton while loading (D9)", () => {
    const { container } = render(
      <HiveSprite
        spriteKey="pam"
        sprite={{ kind: "legacy", url: "/assets/pam.png" }}
        fallbackText="PM"
        isDev={false}
      />,
    );

    expect(container.querySelector('[role="progressbar"]')).toBeNull();
    expect(container.querySelector(".skeleton")).toBeNull();
  });
});
