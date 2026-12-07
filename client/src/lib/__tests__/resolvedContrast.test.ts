/**
 * AC9 — the lane asserts RESOLVED, PAINTED values at the element's actual
 * position, and reports THREE outcomes.
 *
 * The failure class this exists to catch is the one every static check passes:
 * a surface using the correct token whose resolved value is unreadable where it
 * is actually painted. `ts-theme` greps changed lines for colour literals and
 * cannot see it; a token-level test (`themeContrast.test.ts`) asserts the
 * palette and not the composition.
 *
 * The outcome is three-valued because a boolean is the defect. Under jsdom
 * there is no layout, no compositing and no computed styles from a stylesheet
 * (jest.config maps `*.css` to styleMock), so a two-valued check reports a
 * clean pass for exactly the class it exists to find. `usabilityCheck.ts:371-407`
 * already made this distinction for the scroll-region check and wrote down why;
 * this follows it rather than inventing a second convention.
 *
 * Names are looked up loosely and asserted present, so this file typechecks
 * before the check exists — the `KIND: string` trick the
 * `scrollable-region-focusable` block in `usabilityCheck.test.ts` uses.
 */

import * as usabilityCheck from "../usabilityCheck";
import { findUsabilityProblems } from "../usabilityCheck";
import { channels, contrast } from "../../test/contrast";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/** The kind `findUsabilityProblems` reports for a measured-bad pair. */
const KIND: string = "unreadable-contrast";

/** AC9's three outcomes, spelled as the lane's report spells them. */
const MEASURED_GOOD = "measured-good";
const MEASURED_BAD = "measured-bad";
const NOT_MEASURED = "not-measured";

interface ContrastOutcome {
  kind: string;
  reason: string;
  /** Pairs the check actually read a resolved value for. */
  measured: number;
  findings: { kind: string; detail: string }[];
}

const api = usabilityCheck as unknown as {
  checkResolvedContrast?: (root: ParentNode) => ContrastOutcome;
};

function check(root: ParentNode): ContrastOutcome {
  expect(typeof api.checkResolvedContrast).toBe("function");
  return api.checkResolvedContrast!(root);
}

function render(html: string): HTMLElement {
  const root = document.createElement("div");
  root.innerHTML = html;
  document.body.appendChild(root);
  return root;
}

/** Stand in for a layout engine, as the `nested-boxes` block above does. */
function withLayout(): void {
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue({ width: 320, height: 40, top: 12, left: 8 } as DOMRect);
}

afterEach(() => {
  jest.restoreAllMocks();
  document.body.innerHTML = "";
});

/** A readable pair: near-white on the app's own darkest surface. */
const READABLE = "color: rgb(240, 240, 240); background-color: rgb(20, 22, 26);";
/**
 * The regression AC9 names: the class is right, the resolved value is not.
 * `.wm-muted` is a real class in this app, so nothing about the markup looks
 * wrong — only the painted values do.
 */
const UNREADABLE = "color: rgb(120, 120, 120); background-color: rgb(130, 130, 130);";

describe("AC9(a) — under jsdom the check reports NOT MEASURED, not 'no findings'", () => {
  it("reports not-measured for a surface styled only by a stylesheet", () => {
    const outcome = check(render(`<div class="wm-muted"><p>Waiting for permission…</p></div>`));

    expect(outcome.kind).toBe(NOT_MEASURED);
  });

  it("does not report measured-good when it measured nothing", () => {
    /* The whole point. A two-valued outcome returns "good" here, which is a
     * clean pass for the exact failure class the check exists to catch. */
    const outcome = check(render(`<div class="wm-muted">Waiting for permission…</div>`));

    expect(outcome.kind).not.toBe(MEASURED_GOOD);
    expect(outcome.measured).toBe(0);
  });

  it("says in its reason why nothing was measured", () => {
    /* "Not measured" is only honest if the report says so in words a person
     * reads; an unexplained third state reads as a bug in the check. */
    const outcome = check(render(`<div class="wm-muted">x</div>`));

    expect(outcome.reason).not.toBe("");
  });

  it("reports not-measured when colours resolve but nothing is laid out", () => {
    /* Geometry and paint are separate questions, and AC9 asks for the value at
     * the element's ACTUAL POSITION. Kills the mutant that measures colour and
     * skips `getBoundingClientRect` — which would measure an element
     * `display: none` leaves unpainted. */
    const outcome = check(render(`<div style="${UNREADABLE}">Waiting…</div>`));

    expect(outcome.kind).toBe(NOT_MEASURED);
  });

  it("reports not-measured for a laid-out element whose colours do not resolve", () => {
    withLayout();

    const outcome = check(render(`<div class="wm-muted">Waiting…</div>`));

    expect(outcome.kind).toBe(NOT_MEASURED);
  });

  it("stands aside rather than flagging, so jest over prod-shape stays green", () => {
    /* `findUsabilityProblems` runs under jest over the recorded prod-shape
     * fixtures. A not-measured state that files a finding would turn every one
     * of those surfaces red for a reason no implementer can fix. */
    const problems = findUsabilityProblems(render(`<div class="wm-muted">x</div>`));

    expect(problems.map((p) => p.kind)).not.toContain(KIND);
  });

  it("an empty root is not measured either", () => {
    withLayout();

    expect(check(render("")).kind).toBe(NOT_MEASURED);
  });
});

describe("AC9(b) — a correct-token, wrong-resolved-value regression fails the lane", () => {
  beforeEach(withLayout);

  it("reports measured-bad for an unreadable painted pair", () => {
    const outcome = check(render(`<div class="wm-muted" style="${UNREADABLE}">Waiting…</div>`));

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.measured).toBeGreaterThan(0);
  });

  it("reports measured-good for a readable painted pair", () => {
    /* The control. Without it, a check that always says measured-bad passes
     * every assertion in this block. */
    const outcome = check(render(`<div class="wm-muted" style="${READABLE}">Waiting…</div>`));

    expect(outcome.kind).toBe(MEASURED_GOOD);
    expect(outcome.measured).toBeGreaterThan(0);
  });

  it("names the element and the ratio it measured", () => {
    /* A finding a person cannot act on is a finding nobody acts on. */
    const outcome = check(render(`<div class="wm-muted" style="${UNREADABLE}">Waiting…</div>`));

    const detail = outcome.findings.map((f) => f.detail).join(" ");
    expect(detail).toContain("wm-muted");
    expect(detail).toMatch(/\d\.\d/);
  });

  it("surfaces the measured-bad pair through findUsabilityProblems too", () => {
    /* The lane reads `findUsabilityProblems`; a check whose bad outcome never
     * reaches it is a check nothing acts on. */
    const problems = findUsabilityProblems(
      render(`<div class="wm-muted" style="${UNREADABLE}">Waiting…</div>`),
    );

    expect(problems.map((p) => p.kind)).toContain(KIND);
  });

  it("takes the background from the painted ancestor when its own is transparent", () => {
    /* "Resolved, painted values": `background-color: transparent` resolves to
     * `rgba(0, 0, 0, 0)`, and reading that as the backdrop makes every pair
     * look like text on black. Kills the mutant that reads the element's own
     * declaration and stops. */
    const outcome = check(
      render(
        `<div style="background-color: rgb(130, 130, 130);">` +
          `<p class="wm-muted" style="color: rgb(120, 120, 120); background-color: transparent;">Waiting…</p>` +
          `</div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
  });

  it("one unreadable pair among readable ones is still measured-bad", () => {
    /* Kills the mutant that reports the majority, or the first, pair. */
    const outcome = check(
      render(
        `<div style="${READABLE}">ok</div>` +
          `<div style="${READABLE}">ok</div>` +
          `<div class="wm-muted" style="${UNREADABLE}">bad</div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
  });

  it("a measured-bad pair is not downgraded by the presence of unmeasurable ones", () => {
    /* A page is a mix. An outcome that falls back to not-measured whenever
     * anything was unmeasurable loses every real finding on a real page. */
    const outcome = check(
      render(
        `<div class="wm-muted">unmeasurable</div>` +
          `<div class="wm-muted" style="${UNREADABLE}">bad</div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
  });
});

describe("AC9 — the boundary, and the arithmetic it shares with the token tests", () => {
  beforeEach(withLayout);

  /**
   * WCAG 2.x AA for body text. Pinned as a constant the check must expose, so
   * the two tests below sit on either side of the SAME number rather than on
   * either side of two numbers that can drift apart.
   */
  const threshold = (): number => {
    const exported = (usabilityCheck as unknown as { CONTRAST_MIN?: number }).CONTRAST_MIN;
    expect(typeof exported).toBe("number");
    return exported!;
  };

  /** A grey-on-black pair at a chosen ratio, both ends resolved. */
  function pairAt(ratio: number): string {
    for (let level = 0; level <= 255; level += 1) {
      if (contrast([level, level, level], [0, 0, 0]) >= ratio) {
        return `color: rgb(${level}, ${level}, ${level}); background-color: rgb(0, 0, 0);`;
      }
    }
    throw new Error(`no grey reaches ${ratio}:1 on black`);
  }

  it("a pair just over the threshold is measured-good", () => {
    const style = pairAt(threshold() + 0.2);

    expect(check(render(`<div style="${style}">x</div>`)).kind).toBe(MEASURED_GOOD);
  });

  it("a pair just under the threshold is measured-bad", () => {
    /* Both sides of one boundary. An off-by-one in either direction fails one
     * of these two, which a single-sided assertion would not catch. */
    const style = pairAt(threshold() - 0.6);

    expect(check(render(`<div style="${style}">x</div>`)).kind).toBe(MEASURED_BAD);
  });

  it("agrees with contrast.ts's arithmetic rather than carrying a second copy", () => {
    /* AC9 asks the check to REUSE `client/src/test/contrast.ts`'s
     * `contrast()`/`channels()`. It cannot import it: `usabilityCheck.ts` is
     * deliberately import-free (`scripts/visual-qa.mjs` strips `^export ` and
     * evaluates the module inside a browser page), and `contrast.ts` reads
     * `index.css` from `node:fs` at module load. So the in-page arithmetic is a
     * CHECKED COPY, exactly as `isTabbable` is a checked copy of
     * `tabbableWithin` — and this is the test that stops the two from drifting.
     *
     * See this ticket's test-design artifact: the literal import AC9 names is
     * not implementable, and a copy with an agreement test is the honest
     * reading rather than a shortcut.
     */
    const ratio = (usabilityCheck as unknown as {
      contrastRatio?: (fg: string, bg: string) => number;
    }).contrastRatio;
    expect(typeof ratio).toBe("function");

    const cases: [string, string][] = [
      ["rgb(240, 240, 240)", "rgb(20, 22, 26)"],
      ["rgb(120, 120, 120)", "rgb(130, 130, 130)"],
      ["rgb(0, 0, 0)", "rgb(255, 255, 255)"],
      ["rgb(255, 255, 255)", "rgb(255, 255, 255)"],
    ];
    for (const [fg, bg] of cases) {
      const hex = (css: string): string => {
        const [r, g, b] = css.match(/\d+/g)!.map(Number);
        return `#${[r, g, b].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
      };
      expect(ratio!(fg, bg)).toBeCloseTo(contrast(channels(hex(fg)), channels(hex(bg))), 4);
    }
  });
});

describe("AC9 — the lane actually reads the three-valued outcome", () => {
  it("visual-qa.mjs calls the check and handles not-measured", () => {
    /* A check nothing calls is a check that never runs. The runner is the
     * module that transpiles `usabilityCheck.ts` into each live page, so the
     * wiring is asserted at its source rather than inferred.
     */
    const runner = readFileSync(
      join(__dirname, "..", "..", "..", "scripts", "visual-qa.mjs"),
      "utf8",
    );

    expect(runner).toContain("checkResolvedContrast");
    expect(runner).toContain(NOT_MEASURED);
  });
});

/**
 * AC6 (lg-carry-product-2926) — the check keeps applying to letter-free text.
 *
 * The tempting narrowing after a `·` is reported is WCAG's incidental-text
 * carve-out: exempt text carrying no letters or digits. Measured, that
 * exemption's ENTIRE effect on this codebase would be to silence the check's
 * only true positive — across 26 surfaces and 7,865 painted pairs, the one
 * `unreadable-contrast` finding was this glyph. `isLargeText` stays the only
 * carve-out, and it is size-based.
 *
 * The decision is "change nothing", so the risk is that it is reintroduced
 * later without anyone noticing. These are the pins. Each asserts
 * `kind === "measured-bad"` AND `measured > 0`, never `findings.length` alone:
 * a zero-sized jsdom box makes the check return `not-measured` with an EMPTY
 * findings list, so `findings.length === 0` is satisfied by a check that
 * measured nothing (`usabilityCheck.ts:323`).
 */
describe("AC6 — no letter/digit exemption: a letter-free glyph is still held to 4.5:1", () => {
  /** The separator as `QueueRunningSlot.tsx:62` renders it, spaces and all. */
  const MIDDOT = " · ";

  /** `--bd2` on `--bg2`: the 1.7:1 pair the filing run measured on /machine/lanes. */
  const BD2_ON_BG2 = "color: rgb(53, 69, 92); background-color: rgb(24, 32, 46);";

  it("the trap control: without layout the same markup is NOT measured", () => {
    /* Run first, deliberately. It is the proof that the assertions below are
     * about the check's verdict and not about an empty findings list — this
     * case has an empty findings list too, and it means the opposite. */
    const outcome = check(render(`<span style="${BD2_ON_BG2}">${MIDDOT}</span>`));

    expect(outcome.kind).toBe(NOT_MEASURED);
    expect(outcome.measured).toBe(0);
    expect(outcome.findings).toEqual([]);
  });

  describe("on a sized box", () => {
    beforeEach(withLayout);

    it("reports the 1.7:1 separator pair as measured-bad", () => {
      const outcome = check(
        render(`<span class="queue-hierarchy-sep" style="${BD2_ON_BG2}">${MIDDOT}</span>`),
      );

      expect(outcome.kind).toBe(MEASURED_BAD);
      expect(outcome.measured).toBeGreaterThan(0);
      expect(outcome.findings.map((f) => f.kind)).toContain(KIND);
    });

    it.each([
      ["a bare middot with no surrounding spaces", "·"],
      ["punctuation only", "—"],
      ["a bullet between two spaces", MIDDOT],
      ["several separators", "· · ·"],
      ["a glyph with no letters and no digits at all", "»"],
    ])("%s under 4.5:1 is still reported", (_label, textNode) => {
      /* Kills the family of exemptions keyed on the CONTENT: "no letters",
       * "no alphanumerics", "one character", "punctuation only", "whitespace
       * either side". Each would silence at least one of these rows. */
      const outcome = check(render(`<span style="${BD2_ON_BG2}">${textNode}</span>`));

      expect(outcome.kind).toBe(MEASURED_BAD);
      expect(outcome.measured).toBeGreaterThan(0);
    });

    it("a letter-free glyph at micro size is still reported", () => {
      /* The separator is painted at `--fs-micro` (11px) / `--fs-small` (12px).
       * Kills the exemption dressed as a size rule — small text is held to a
       * HIGHER bar, never a lower one. */
      const outcome = check(
        render(`<span style="${BD2_ON_BG2} font-size: 11px;">${MIDDOT}</span>`),
      );

      expect(outcome.kind).toBe(MEASURED_BAD);
      expect(outcome.measured).toBeGreaterThan(0);
    });

    it("the control: a letter-free glyph ABOVE 4.5:1 is measured-good", () => {
      /* Without this, a check that reported every letter-free glyph as bad
       * would pass every assertion above. */
      const outcome = check(render(`<span style="${READABLE}">${MIDDOT}</span>`));

      expect(outcome.kind).toBe(MEASURED_GOOD);
      expect(outcome.measured).toBeGreaterThan(0);
    });

    it("isLargeText remains the one carve-out, and it still applies", () => {
      /* The symmetric half: pinning "no content exemption" must not be read as
       * "no exemption at all". A 24px glyph between 3:1 and 4.5:1 is good. */
      const outcome = check(
        render(`<span style="color: rgb(99, 99, 99); background-color: rgb(0, 0, 0); font-size: 24px;">${MIDDOT}</span>`),
      );

      expect(outcome.kind).toBe(MEASURED_GOOD);
      expect(outcome.measured).toBeGreaterThan(0);
    });

    it("the same 24px glyph under 3:1 is reported, so the carve-out is not a hole", () => {
      const outcome = check(
        render(`<span style="${BD2_ON_BG2} font-size: 24px;">${MIDDOT}</span>`),
      );

      expect(outcome.kind).toBe(MEASURED_BAD);
      expect(outcome.measured).toBeGreaterThan(0);
    });

    it("exposes no letter/digit exemption as a constant or a flag", () => {
      /* A named export is how such a carve-out would arrive, and the test
       * above only catches it once it is WIRED IN. This catches it at the
       * boundary, before a later caller reaches for it. */
      const exported = Object.keys(usabilityCheck);

      expect(exported.filter((name) => /incidental|letter|alphanumeric|glyph/i.test(name))).toEqual(
        [],
      );
    });
  });
});
