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

/**
 * The sentence an animated body's failure gets (criterion 11, spec R12).
 *
 * `toastMessage` has one non-dev sentence for both branches — `is drawn as its
 * standing pose instead` — and `reportSpriteLoadFailure` cannot tell an owned
 * (animated) cell from a static one, so for an animated body it names a pose that is
 * not on screen. R12 puts the discriminator in the options bag that already exists;
 * the flag is spelled `animated` here (test-design's choice, recorded as an
 * assumption — R12 fixes the bag, not the key).
 *
 * The EXACT animated copy is the implementer's within R12's constraint, so these
 * tests pin what can be checked: the false claim is gone, the tail is kept, the
 * sentence is real, and neither of the two branches that were already true changes.
 * That the new sentence is TRUE of what criterion 10 renders is checked by a reader
 * against R11, not by a string match here.
 *
 * Written before the branch exists: red at HEAD on the first case.
 */
describe("the toast sentence for an ANIMATED body (criterion 11, R12)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
    useToastStore.getState().clear();
  });

  const messageFor = (options: Parameters<typeof reportSpriteLoadFailure>[2]): string => {
    reportSpriteLoadFailure("pam", "/assets/hero/walk.png", options);
    const toasts = useToastStore.getState().toasts;
    expect(toasts).toHaveLength(1);
    return toasts[0]!.message;
  };

  it("does not claim a standing pose is drawn, because none is", () => {
    // The defect itself. `pose` and not just `standing pose`: a reword to "its
    // default pose" would be equally untrue and would pass the narrower check.
    const message = messageFor({ isDev: false, animated: true });
    expect(message).not.toContain("standing pose");
    expect(message).not.toMatch(/\bpose\b/i);
  });

  it("still names the sprite and still points at the Alt+G panel", () => {
    // The tail stays on both branches (R12): the panel holds the url either way, and
    // it is the only place a developer can read it. Guards a fix that removed the
    // untrue clause and left `pam . Press Alt+G…` or a bare key behind.
    const message = messageFor({ isDev: false, animated: true });
    expect(message.startsWith("pam ")).toBe(true);
    expect(message.endsWith("Press Alt+G for the sprite list.")).toBe(true);
    const sentence = message.slice("pam ".length, -"Press Alt+G for the sprite list.".length).trim();
    expect(sentence.length).toBeGreaterThan(8);
  });

  it("says something different from the static branch's sentence", () => {
    // Two branches that render the same string are one branch with extra code: the
    // criterion is that an animated failure reads differently, because what is on
    // screen is different.
    const animated = messageFor({ isDev: false, animated: true });
    __resetSpriteLoadFailuresForTest();
    useToastStore.getState().clear();
    const static_ = messageFor({ isDev: false, animated: false });
    expect(animated).not.toBe(static_);
  });

  it("leaves the development wording verbatim", () => {
    // R12 is explicit: `is marked in magenta` is unchanged, because in dev the
    // magenta marker IS what criterion 10 draws for an animated body too.
    expect(messageFor({ isDev: true, animated: true })).toBe(
      "pam is marked in magenta. Press Alt+G for the sprite list.",
    );
  });

  it("leaves the static non-dev sentence alone, flag absent or false", () => {
    // R12 adds a branch; it does not reword the existing one, which is true of the
    // static branch. Both spellings, because a default flipped to `animated: true`
    // would reword every static body's toast and no other test here would notice.
    expect(messageFor({ isDev: false, animated: false })).toBe(
      "pam is drawn as its standing pose instead. Press Alt+G for the sprite list.",
    );
    __resetSpriteLoadFailuresForTest();
    useToastStore.getState().clear();
    expect(messageFor({ isDev: false })).toBe(
      "pam is drawn as its standing pose instead. Press Alt+G for the sprite list.",
    );
  });
});
