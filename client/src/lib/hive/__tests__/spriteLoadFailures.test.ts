import { useToastStore } from "../../../state/toastStore";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
  reportSpriteLoadFailure,
} from "../spriteLoadFailures";

describe("reportSpriteLoadFailure (R4, D6)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
    useToastStore.getState().clear();
  });

  it("dedupes recorded failures by URL and coalesces to one warning toast per page session (prod)", () => {
    reportSpriteLoadFailure("pam", "/assets/pam.png", { isDev: false });
    reportSpriteLoadFailure("pam-dup", "/assets/pam.png", { isDev: false });
    reportSpriteLoadFailure("dwight", "/assets/dwight.png", { isDev: false });

    expect(getSpriteLoadFailures()).toEqual([
      { key: "pam", url: "/assets/pam.png" },
      { key: "dwight", url: "/assets/dwight.png" },
    ]);

    const toasts = useToastStore.getState().toasts;
    expect(toasts).toHaveLength(1);
    expect(toasts[0]).toMatchObject({
      tone: "warning",
      title: "Hive sprite failed to load",
      message: "pam is drawn as its standing pose instead. Press Alt+G for the sprite list.",
    });
  });

  it("uses the development toast copy when isDev is true", () => {
    reportSpriteLoadFailure("pam", "/assets/pam.png", { isDev: true });

    const toasts = useToastStore.getState().toasts;
    expect(toasts).toHaveLength(1);
    expect(toasts[0]).toMatchObject({
      tone: "warning",
      title: "Hive sprite failed to load",
      message: "pam is marked in magenta. Press Alt+G for the sprite list.",
    });
  });
});
