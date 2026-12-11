/**
 * lg-carry-product-3030 — `checkResolvedContrast` must not return a confident
 * number for a pair it never looked at.
 *
 * Two measurement gaps, one honesty class. (R1) ancestor/self `opacity` is
 * never read, so every reported ratio inside a faded group is HIGHER than the
 * painted one — false negatives only, and the live instance is
 * `.queue-lane-item.is-busy { opacity: 0.55 }`. (R2) `::before`/`::after`
 * `content:` text is never measured at all, because the element loop requires
 * an own text node, so `.queue-lane-item-timing > span + span::before` could
 * not have been found however badly it was coloured.
 *
 * Both branches are settled (spec 63f97d4c, plan e4dc06c9): opacity is
 * COMPOSITED, not bailed on, and pseudo text IS measured behind a one-per-call
 * engine gate. The rejected branches are in the ticket's out_of_scope and are
 * deliberately untested here.
 *
 * A sibling of `resolvedContrast.test.ts`, which holds AC9's and AC6's pins
 * for the same function and is at 425 of its 1200-line cap; this file carries
 * its own small harness rather than growing that one past a limit the next
 * person to add a test would inherit. The harness is deliberately a copy, as
 * `usabilityCheck.ts`'s own `isTabbable` is: three functions, no behaviour.
 *
 * Every assertion states, in its comment, the smallest wrong implementation
 * that would still pass the assertions around it.
 */

import * as usabilityCheck from "../usabilityCheck";
import { findUsabilityProblems } from "../usabilityCheck";
import { channels, contrast, token } from "../../test/contrast";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/** The kind `findUsabilityProblems` reports for a measured-bad pair. */
const KIND: string = "unreadable-contrast";
const MEASURED_GOOD = "measured-good";
const MEASURED_BAD = "measured-bad";
const NOT_MEASURED = "not-measured";

interface ContrastOutcome {
  kind: string;
  reason: string;
  measured: number;
  findings: { kind: string; detail: string }[];
}

/** Looked up loosely so this file typechecks before the behaviour exists. */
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

/** Stand in for a layout engine: jsdom lays nothing out. */
function withLayout(): void {
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue({ width: 320, height: 40, top: 12, left: 8 } as DOMRect);
}

/** The pair `resolvedContrast.test.ts` uses for "wrong resolved value". */
const UNREADABLE = "color: rgb(120, 120, 120); background-color: rgb(130, 130, 130);";
/** A readable pair: near-white on the app's own darkest surface. */
const READABLE = "color: rgb(240, 240, 240); background-color: rgb(20, 22, 26);";

afterEach(() => {
  jest.restoreAllMocks();
  document.body.innerHTML = "";
});

/** `#rrggbb` as the check prints a colour. */
const rgbOf = (hex: string): string => `rgb(${channels(hex).join(", ")})`;

/**
 * `above` painted at `alpha` over the opaque `below`, rounded as the check
 * rounds (it prints integer channels and measures what it printed).
 *
 * The expected ratios below are COMPUTED from `index.css` through this and
 * `contrast()`, never hardcoded: a number typed in by hand is a second copy of
 * the arithmetic, and the one test that matters most here is the one that
 * cannot drift from the token table the operator will read it against.
 */
function over(above: string, below: string, alpha: number): number[] {
  const back = channels(below);
  return channels(above).map((v, i) => Math.round(alpha * v + (1 - alpha) * back[i]));
}

/** The three tokens the live instance is painted from. */
const TXL = token("txl");
const BG3 = token("bg3");
const BG2 = token("bg2");

/**
 * The live shape, as `ParallelQueueVisualization.css:214-258` paints it:
 * `.queue-lane-item.is-busy { opacity: 0.55 }` over the lane's own `--bg2`,
 * with `.queue-lane-item-sub` at `--txl` inside it.
 *
 * `jest.config.cjs` maps `*.css` to a style mock, so nothing of that
 * stylesheet reaches jsdom — every fixture declares its own values inline.
 */
function laneItem(opacity: string, inner = `color: ${rgbOf(TXL)};`): string {
  return (
    `<div style="background-color: ${rgbOf(BG2)};">` +
    `<div class="queue-lane-item is-busy" style="opacity: ${opacity}; background-color: ${rgbOf(BG3)};">` +
    `<div class="queue-lane-item-sub" style="${inner}">4 running</div>` +
    `</div></div>`
  );
}

/** The ratio printed in a finding's detail, or NaN where it prints none. */
function ratioIn(detail: string): number {
  return parseFloat(/(\d+\.\d+):1/.exec(detail)?.[1] ?? "NaN");
}

describe("AC1 / R1 — ancestor opacity is composited, so the ratio is the painted one", () => {
  beforeEach(withLayout);

  it("the control: the same markup at full strength is measured-good at 4.55:1", () => {
    /* Run first, and the reason the test below means anything. `--txl` on
     * `--bg3` is 4.55:1 and PASSES; only the 0.55 group makes it fail. Without
     * this control, an implementation that reports every nested pair as
     * unreadable passes the whole block. */
    const outcome = check(render(laneItem("1")));

    expect(outcome.kind).toBe(MEASURED_GOOD);
    expect(outcome.measured).toBeGreaterThan(0);
    expect(contrast(channels(TXL), channels(BG3))).toBeCloseTo(4.55, 1);
  });

  it("reports the 0.55 busy lane row as measured-bad with a pair actually measured", () => {
    /* AC1 verbatim: `kind === 'measured-bad'` AND `measured > 0`, never
     * `findings.length` — a zero-sized box returns not-measured with an EMPTY
     * findings list, so `findings.length === 0` is also what a check that
     * measured nothing returns (see the AC6 trap control above). */
    const outcome = check(render(laneItem("0.55")));

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.measured).toBeGreaterThan(0);
    expect(outcome.findings.map((f) => f.kind)).toContain(KIND);
  });

  it("composites BOTH ends through the group onto the layer behind it", () => {
    /* The arithmetic, to the digit the check prints, computed from index.css.
     *
     * Three wrong implementations survive a loose `< 4.5` assertion and die
     * here: multiplying the RATIO by the opacity (4.55 x 0.55 = 2.50),
     * compositing only the foreground and comparing it against the group's own
     * un-composited background (2.53), and compositing against the wrong base.
     * Only "both ends through the same group stack onto the first opaque layer
     * behind it" lands on 2.36. */
    const expected = contrast(over(TXL, BG2, 0.55), over(BG3, BG2, 0.55));
    expect(expected).toBeGreaterThan(2.3);
    expect(expected).toBeLessThan(2.4);

    const outcome = check(render(laneItem("0.55")));

    expect(outcome.kind).toBe(MEASURED_BAD);
    const detail = outcome.findings[0].detail;
    expect(ratioIn(detail)).toBeCloseTo(expected, 1);
    expect(detail).toContain(`paints rgb(${over(TXL, BG2, 0.55).join(", ")})`);
    expect(detail).toContain(`on rgb(${over(BG3, BG2, 0.55).join(", ")})`);
  });

  it("an opaque background INSIDE the group is not the base of the composite", () => {
    /* The seam the cheap implementation gets wrong. `backdrop()` stops at the
     * first opaque layer; if the accumulation reuses that answer, a group whose
     * opaque layer sits inside it composites against itself and the ratio comes
     * back at full strength. The base must be the first opaque layer BEHIND the
     * OUTERMOST sub-1 group. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div class="queue-lane-item" style="opacity: 0.55;">` +
          `<div style="background-color: ${rgbOf(BG3)};">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</div></div></div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(ratioIn(outcome.findings[0].detail)).toBeCloseTo(
      contrast(over(TXL, BG2, 0.55), over(BG3, BG2, 0.55)),
      1,
    );
  });

  it("opacity on the element itself counts, not only on an ancestor", () => {
    /* "ancestor-or-self". An implementation that starts the walk at
     * `parentElement` misses every `opacity` declared beside the `color` it is
     * measuring — and that is one declaration away from the live instance. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<p class="queue-lane-item-sub" style="opacity: 0.55; background-color: ${rgbOf(BG3)}; color: ${rgbOf(TXL)};">4 running</p>` +
          `</div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.measured).toBeGreaterThan(0);
  });

  it("a READABLE pair inside a 0.55 group is still measured-good", () => {
    /* Kills "any accumulated opacity below 1 is a finding", which would pass
     * every other assertion in this block and redden 100 fractional-opacity
     * declarations across client/src for no reason. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div class="faded" style="opacity: 0.55;">` +
          `<span style="color: rgb(255, 255, 255);">4 running</span>` +
          `</div></div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_GOOD);
    expect(outcome.measured).toBeGreaterThan(0);
  });

  it("is deterministic: the same tree measured twice gives the same answer", () => {
    /* A one-per-call capability gate, a cached probe or a module-level
     * accumulator are all easy to leave in a state the second call reads.
     * Determinism is the property `npm run visual-qa` and its 26 routes
     * depend on. */
    const root = render(laneItem("0.55"));

    expect(check(root)).toEqual(check(root));
  });
});

describe("UI-D2 — the parenthetical that reconciles the ratio with the token table", () => {
  beforeEach(withLayout);

  it("names the accumulated opacity and the nearest group that declares it", () => {
    /* UI-D2's stated reason: without this, the 4.55:1 the token table gives for
     * `--txl` on `--bg3` makes a CORRECT 2.36:1 finding read as a bug in the
     * check, and the operator's next act — opening that CSS rule — has no
     * address. */
    const outcome = check(render(laneItem("0.55")));

    expect(outcome.kind).toBe(MEASURED_BAD);
    const detail = outcome.findings[0].detail;
    expect(detail).toContain("(painted through opacity 0.55 on .queue-lane-item)");
    expect(detail.endsWith("(painted through opacity 0.55 on .queue-lane-item)")).toBe(true);
  });

  it("groups repeated rows into one finding with its count, as the copy shows", () => {
    /* UI-D2's example is `.queue-lane-item-sub ×3 …`: six busy lanes each
     * carrying three labels is 18 pairs, and one finding per element would
     * bury the surface. Grouping by name with `×count` is unchanged by this
     * ticket (UI-D8), so this is the pin that it SURVIVES the change — a
     * composite computed per element could easily stop reusing the group. */
    const row = `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>`;
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div class="queue-lane-item is-busy" style="opacity: 0.55; background-color: ${rgbOf(BG3)};">` +
          row.repeat(3) +
          `</div></div>`,
      ),
    );

    expect(outcome.findings).toHaveLength(1);
    expect(outcome.measured).toBe(3);
    expect(outcome.findings[0].detail).toMatch(
      /^\.queue-lane-item-sub ×3 paints .* \(painted through opacity 0\.55 on \.queue-lane-item\)$/,
    );
  });

  it("nested groups multiply, and the parenthetical says how many", () => {
    /* 0.7 x 0.4 = 0.27999999999999997 in IEEE754. The copy is `0.28`: two
     * decimal places. An implementation that interpolates the product raw
     * prints seventeen digits into an operator-facing string. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div class="queue-lane" style="opacity: 0.7;">` +
          `<div class="queue-lane-item" style="opacity: 0.4; background-color: ${rgbOf(BG3)};">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</div></div></div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.findings[0].detail).toContain("(painted through opacity 0.28 — 2 groups, nearest .queue-lane-item)");
  });

  it("drops trailing zeros rather than padding to 2 dp", () => {
    /* "to 2 dp with trailing zeros dropped" — `0.5`, not `0.50`.
     * `toFixed(2)` alone fails this; `toFixed(2)` then trimming does not. */
    const outcome = check(render(laneItem("0.5")));

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.findings[0].detail).toContain("opacity 0.5 on");
    expect(outcome.findings[0].detail).not.toContain("0.50");
  });

  it("names the nearest group by its tag where that element has no class", () => {
    /* "first class ... or tag name, where unclassed". Asserted loosely on the
     * leading dot, which the copy does not settle for a tag name, and tightly
     * on the part the operator searches for. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<section style="opacity: 0.55; background-color: ${rgbOf(BG3)};">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</section></div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.findings[0].detail).toMatch(
      /\(painted through opacity 0\.55 on \.?section\)$/,
    );
  });

  it("adds no parenthetical where every opacity on the chain is 1", () => {
    /* Byte-identical to today's wording. An implementation that always appends
     * the parenthetical would rewrite 7,865 painted pairs' worth of detail
     * strings for no information. */
    const outcome = check(
      render(
        `<div style="background-color: rgb(130, 130, 130); opacity: 1;">` +
          `<p class="wm-muted" style="color: rgb(120, 120, 120); opacity: 1;">Waiting…</p>` +
          `</div>`,
      ),
    );

    expect(outcome.findings[0].detail).toBe(
      ".wm-muted ×1 paints rgb(120, 120, 120) on rgb(130, 130, 130) at its actual position — " +
        // 1.1488…:1 from the unchanged WCAG formula (relativeLuminance/contrastRatio), not 1.0 —
        // the literal here was a test-authoring arithmetic error, not a behavioral decision.
        "1.1:1, under the 4.5:1 this text needs to be readable",
    );
  });

  it("an undeclared opacity reads as 1, not as NaN", () => {
    /* jsdom 26.1.0 returns `""` — not `"1"` — for an element with no opacity
     * declaration, and `parseFloat("")` is NaN (plan F1). Without a default of
     * 1, every element under jsdom accumulates NaN, every ratio becomes NaN,
     * and the check silently degrades to measuring nothing while still
     * reporting a kind. This fixture declares no opacity anywhere. */
    const outcome = check(
      render(
        `<div style="background-color: rgb(130, 130, 130);">` +
          `<p class="wm-muted" style="color: rgb(120, 120, 120);">Waiting…</p>` +
          `</div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.measured).toBe(1);
    expect(outcome.findings[0].detail).not.toContain("NaN");
    expect(outcome.findings[0].detail).not.toContain("painted through opacity");
    expect(outcome.reason).toContain("1 of 1 measured pair(s) resolve to an unreadable ratio");
  });
});

describe("UI-D3 — not-measured copy, and the separate case of opacity 0", () => {
  beforeEach(withLayout);

  /** UI-D3's two clauses, verbatim, with their count substituted for `N`. */
  const unresolvable = (n: number): string =>
    `${n} inside an element with opacity below 1 with no opaque layer behind it, so the painted colour cannot be resolved`;
  const transparent = (n: number): string => `${n} fully transparent (opacity 0), not painted at all`;

  it("a sub-1 group with no opaque layer behind it is not-measured, and says why", () => {
    /* The one case the bail survives for. Compositing against a guess is the
     * defect this ticket is about, so the honest answer is the third outcome —
     * but silently, it reads as the fix breaking the check (risk K1). */
    const outcome = check(
      render(
        `<div class="queue-lane-item" style="opacity: 0.55;">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</div>`,
      ),
    );

    expect(outcome.kind).toBe(NOT_MEASURED);
    expect(outcome.measured).toBe(0);
    expect(outcome.reason).toContain(unresolvable(1));
  });

  it("is the only clause that mentions an opacity below 1, so a grep returns exactly those pairs", () => {
    /* UI-D3's stated purpose: `grep opacity` over summary.json returns the
     * pairs the fix could not resolve. One clause, one meaning. */
    const outcome = check(
      render(
        `<div class="queue-lane-item" style="opacity: 0.55;">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</div>` +
          `<div class="wm-muted">no resolved paint at all</div>` +
          `<div style="${UNREADABLE}" class="sized">also here</div>`,
      ),
    );

    const mentions = outcome.reason.split(/,\s|\.\s/).filter((part) => part.includes("opacity"));
    expect(mentions).toHaveLength(1);
    expect(mentions[0]).toContain("opacity below 1");
  });

  it("an accumulated opacity of exactly 0 is never a finding and never measured", () => {
    /* This ticket's own defect, re-introduced by its fix (risk K2): compositing
     * at alpha 0 flattens the foreground onto the background and reports a
     * confident 1.0:1 finding about text nobody can see, sending the operator
     * hunting a contrast bug that does not exist. `shown()` cannot catch it —
     * jsdom implements no `checkVisibility`, so the opacity-0 element arrives
     * at the measurement looking fully painted. It must be excluded BEFORE a
     * ratio is computed, not filtered afterwards. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div class="queue-lane-item" style="opacity: 0;">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</div></div>`,
      ),
    );

    expect(outcome.findings).toEqual([]);
    expect(outcome.measured).toBe(0);
    expect(outcome.reason).toContain(transparent(1));
    expect(outcome.reason).not.toContain(unresolvable(1));
  });

  it("nested groups multiplying to 0 are fully transparent, not unresolvable", () => {
    /* 0.5 x 0 = 0. The two clauses must not collapse into one: an unpainted
     * pair is not a pair the check failed to resolve. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div style="opacity: 0.5;"><div style="opacity: 0;">` +
          `<div class="queue-lane-item-sub" style="color: ${rgbOf(TXL)};">4 running</div>` +
          `</div></div></div>`,
      ),
    );

    expect(outcome.reason).toContain(transparent(1));
    expect(outcome.reason).not.toContain("opacity below 1");
  });

  it("a pseudo-only pair unresolvable due to opacity is disclosed exactly like an own-text one (review finding)", () => {
    /* Found in review (lg-carry-product-3030): the pseudo loop calls
     * `resolveAt` and, on `!resolved.ok`, just `continue`s instead of routing
     * through the same unpainted/opacityUnresolved/transparentOpacity counters
     * the own-text branch uses. A `::before` pair inside a sub-1-opacity group
     * with no opaque layer behind it is silently dropped: not counted, not in
     * `measured`, not in `reason` — the exact "confident number for a pair it
     * did not look at" class this ticket exists to close, one code path over.
     * This element has NO own text, isolating the pseudo path. */
    withPseudoEngine([[".sep", "::before", { content: "'· '", color: "rgb(255, 255, 255)" }]]);

    const outcome = check(
      render(`<div class="queue-lane-item" style="opacity: 0.55;"><span class="sep"></span></div>`),
    );

    expect(outcome.kind).toBe(NOT_MEASURED);
    expect(outcome.reason).toContain(unresolvable(1));
  });

  it("an opacity-0 pair beside a real finding neither hides it nor joins it", () => {
    /* A page is a mix. Kills the implementation that returns not-measured for
     * the whole surface as soon as one pair is unpainted — and the one that
     * counts the invisible pair in `measured`. */
    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div style="opacity: 0;"><span class="invisible" style="color: ${rgbOf(TXL)};">hidden</span></div>` +
          `</div>` +
          laneItem("0.55"),
      ),
    );

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.measured).toBe(1);
    expect(outcome.findings.map((f) => f.detail).join(" ")).not.toContain("invisible");
    expect(outcome.reason).toContain(transparent(1));
  });
});

/* --- R2: ::before / ::after ------------------------------------------------
 *
 * jsdom 26.1.0 does not implement `getComputedStyle(elt, pseudoElt)`: it does
 * NOT throw, it logs `Not implemented` to the virtual console and returns the
 * ELEMENT's own declaration with `content === ""` (plan F2, re-probed in this
 * worktree). So a real-pseudo assertion is impossible under jsdom, and the
 * no-measure branch is pinned against the engine we actually have.
 *
 * The measuring branch is therefore stubbed — and the stub answers EVERY
 * signal an engine could be asked by (a `content` a browser would return, and
 * a `checkVisibility` that exists), so the tests pin the BEHAVIOUR and not one
 * implementation of the capability gate.
 */

/** What a browser returns for a pseudo-element nothing styles. */
const PSEUDO_DEFAULTS: Record<string, string> = {
  content: "none",
  color: "rgb(255, 255, 255)",
  backgroundColor: "rgba(0, 0, 0, 0)",
  backgroundImage: "none",
  opacity: "1",
  fontSize: "13px",
  fontWeight: "400",
};

function declaration(props: Record<string, string>): CSSStyleDeclaration {
  const merged = { ...PSEUDO_DEFAULTS, ...props };
  return {
    ...merged,
    getPropertyValue: (name: string) =>
      merged[name.replace(/-([a-z])/g, (_all, c: string) => c.toUpperCase())] ?? "",
  } as unknown as CSSStyleDeclaration;
}

/** `[selector, pseudo, declared properties]`. */
type PseudoRule = [string, string, Record<string, string>];

const restorePseudoShims: (() => void)[] = [];

/**
 * An engine that CAN be asked for a pseudo-element's computed style.
 *
 * Element styles still come from the real jsdom, so the element half of every
 * assertion below runs the real path: the stub covers the one call jsdom
 * cannot answer, not the check's own arithmetic.
 */
function withPseudoEngine(rules: PseudoRule[] = []): void {
  const proto = Element.prototype as unknown as { checkVisibility?: () => boolean };
  if (typeof proto.checkVisibility !== "function") {
    proto.checkVisibility = () => true;
    restorePseudoShims.push(() => {
      delete proto.checkVisibility;
    });
  }
  const real = window.getComputedStyle.bind(window);
  jest
    .spyOn(window, "getComputedStyle")
    .mockImplementation(((el: Element, pseudo?: string | null) => {
      if (pseudo === undefined || pseudo === null || pseudo === "") return real(el);
      const hit = rules.find(([selector, name]) => name === pseudo && el.matches(selector));
      return declaration(hit ? hit[2] : {});
    }) as typeof window.getComputedStyle);
}

afterEach(() => {
  while (restorePseudoShims.length > 0) restorePseudoShims.pop()!();
});

/** The live instance: `.queue-lane-item-timing > span + span::before`. */
const TIMING_ROW =
  `<div style="background-color: ${rgbOf(BG3)};">` +
  `<div class="queue-lane-item-timing"><span>12s</span><span>queued</span></div>` +
  `</div>`;

describe("AC2 / UI-D6 — under jsdom nothing is claimed about pseudo text", () => {
  beforeEach(withLayout);

  /** UI-D6's fixed clause for an engine that cannot be asked. */
  const NOT_READ =
    "pseudo-element text (::before/::after) was not read on this engine, so nothing is claimed about it";

  it("says so on a measured-bad surface", () => {
    /* The same shape as the `background-image` bail the module already carries:
     * silence is what makes a gap read as a pass. This clause is the half of
     * AC2 that a doc comment alone could not satisfy. */
    expect(check(render(laneItem("0.55"))).reason).toContain(NOT_READ);
  });

  it("says so on a measured-GOOD surface, where silence reads as a clean pass", () => {
    /* The load-bearing one. A `measured-good` surface with an unmeasured
     * `::before` is exactly the false clean pass this ticket is about. */
    expect(check(render(laneItem("1"))).reason).toContain(NOT_READ);
  });

  it("says so on a not-measured surface too", () => {
    expect(check(render(`<div class="wm-muted">x</div>`)).reason).toContain(NOT_READ);
  });

  it("asks the engine ONCE per call, not once per element", () => {
    /* Risk K4: jsdom logs `Not implemented: window.getComputedStyle(elt,
     * pseudoElt)` to the virtual console on every such call, so a per-element
     * probe floods every prod-shape jest run with one line per element — and
     * UI-D9 forbids the per-element probe outright. Ten text-carrying elements
     * here; a per-element probe makes this 10 or 20. */
    let pseudoReads = 0;
    const real = window.getComputedStyle.bind(window);
    jest.spyOn(window, "getComputedStyle").mockImplementation(((el: Element, pseudo?: string | null) => {
      if (pseudo === undefined || pseudo === null || pseudo === "") return real(el);
      pseudoReads += 1;
      // jsdom's own answer: the element's declaration, with no content.
      return declaration({ content: "" });
    }) as typeof window.getComputedStyle);

    const rows = Array.from({ length: 10 }, (_, i) => `<span style="${READABLE}">row ${i}</span>`);
    check(render(rows.join("")));

    // The lower bound is half the assertion: today the answer is 0, and a
    // check that never asks the engine at all also "does not flood".
    expect(pseudoReads).toBeGreaterThanOrEqual(1);
    expect(pseudoReads).toBeLessThanOrEqual(2);
  });

  it("reads the element loop once, adding no DOM traversal", () => {
    /* UI-D9: the pseudo read is a second `getComputedStyle` on the loop that is
     * already running, never a second pass over the tree. */
    const root = render(TIMING_ROW);
    const spy = jest.spyOn(root, "querySelectorAll");

    check(root);

    expect(spy).toHaveBeenCalledTimes(1);
  });
});

describe("AC2 / UI-D5 — where the engine can be asked, pseudo text is measured", () => {
  beforeEach(withLayout);

  /** `--txl` on `--bg3` is 4.55:1 at full strength (F3) — used where a test fades it below 4.5 itself. */
  const SEPARATOR: Record<string, string> = { content: "'· '", color: rgbOf(TXL) };
  /** A pair the separator's own colour cannot be confused with. */
  const READABLE_PSEUDO: Record<string, string> = { content: "'· '", color: "rgb(255, 255, 255)" };
  /** Unreadable against `--bg3` at FULL strength (close to it, unlike `SEPARATOR`/TXL which passes at 4.55:1). */
  const UNREADABLE_PSEUDO: Record<string, string> = { content: "'· '", color: "rgb(40, 50, 65)" };

  it("measures an unreadable ::before and names it so its CSS rule can be pasted into a search", () => {
    /* UI-D5: the element has no class, so the name is its nearest classed
     * ancestor's first class plus its own tag. `.queue-lane-item-timing
     * span::before` is the string the operator searches the stylesheet for —
     * a finding named `.span::before`, or named after the ancestor alone,
     * finds nothing. This separator is the one the live run on /machine/lanes
     * could not have found however badly it was coloured. */
    withPseudoEngine([[".queue-lane-item-timing span", "::before", UNREADABLE_PSEUDO]]);

    const outcome = check(render(TIMING_ROW));

    const details = outcome.findings.map((f) => f.detail);
    expect(details.join(" ")).toContain(".queue-lane-item-timing span::before");
    expect(outcome.kind).toBe(MEASURED_BAD);
  });

  it("names a classed element's pseudo by its own first class", () => {
    withPseudoEngine([[".sep", "::before", UNREADABLE_PSEUDO]]);

    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG3)};"><span class="sep extra">12s</span></div>`,
      ),
    );

    expect(outcome.findings.map((f) => f.detail).join(" ")).toContain(".sep::before");
  });

  it("measures ::after as well as ::before", () => {
    /* Kills the implementation that reads one and forgets the other — and
     * `::after` is where a trailing separator lives. */
    withPseudoEngine([[".sep", "::after", UNREADABLE_PSEUDO]]);

    const outcome = check(
      render(`<div style="background-color: ${rgbOf(BG3)};"><span class="sep">12s</span></div>`),
    );

    expect(outcome.findings.map((f) => f.detail).join(" ")).toContain(".sep::after");
  });

  it("counts pseudo pairs in `measured` and discloses how many it read", () => {
    /* UI-D6 and risk K7: `measured` must count what was actually measured, and
     * the disclosure is what makes that number checkable. One element with own
     * text plus one readable `::before` is TWO measured pairs, one of them
     * pseudo. */
    withPseudoEngine([[".sep", "::before", READABLE_PSEUDO]]);

    const outcome = check(
      render(
        `<div style="background-color: rgb(20, 22, 26);">` +
          `<span class="sep" style="color: rgb(240, 240, 240);">12s</span></div>`,
      ),
    );

    expect(outcome.kind).toBe(MEASURED_GOOD);
    expect(outcome.measured).toBe(2);
    expect(outcome.reason).toContain("including 1 ::before/::after pair(s)");
  });

  it("discloses the pseudo read on a measured-BAD surface too", () => {
    withPseudoEngine([[".queue-lane-item-timing span", "::before", SEPARATOR]]);

    expect(check(render(TIMING_ROW)).reason).toContain("including 2 ::before/::after pair(s)");
  });

  it("drops the not-read clause once pseudo text WAS read", () => {
    /* The two clauses are mutually exclusive answers to one question. A surface
     * carrying both tells the operator nothing. */
    withPseudoEngine([[".sep", "::before", READABLE_PSEUDO]]);

    const outcome = check(
      render(
        `<div style="background-color: rgb(20, 22, 26);">` +
          `<span class="sep" style="color: rgb(240, 240, 240);">12s</span></div>`,
      ),
    );

    expect(outcome.reason).toContain("including 1 ::before/::after pair(s)");
    expect(outcome.reason).not.toContain("was not read on this engine");
  });

  it("a pseudo-element with no content is not a pair", () => {
    /* `content: none` is the answer for 98 of this app's `::before`/`::after`
     * selectors that paint no text. Counting them would inflate `measured` with
     * pairs nothing paints — the mirror of the opacity-0 defect. */
    withPseudoEngine([[".sep", "::before", { content: "none" }]]);

    const outcome = check(
      render(
        `<div style="background-color: rgb(20, 22, 26);">` +
          `<span class="sep" style="color: rgb(240, 240, 240);">12s</span></div>`,
      ),
    );

    expect(outcome.measured).toBe(1);
    expect(outcome.findings).toEqual([]);
    expect(outcome.reason).not.toContain("including 1 ::before/::after pair(s)");
  });

  it("composites a pseudo pair through the accumulated opacity, like any other", () => {
    /* R2's constraint, and the live shape: the separator sits inside the same
     * `.queue-lane-item.is-busy` group as the labels beside it. An
     * implementation that measures pseudo text at full strength re-introduces
     * exactly the defect R1 fixes, one code path over. */
    withPseudoEngine([[".sep", "::before", SEPARATOR]]);

    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG2)};">` +
          `<div class="queue-lane-item" style="opacity: 0.55; background-color: ${rgbOf(BG3)};">` +
          `<span class="sep">12s</span></div></div>`,
      ),
    );

    const pseudo = outcome.findings.find((f) => f.detail.includes("::before"));
    expect(pseudo).toBeDefined();
    expect(pseudo!.detail).toContain("(painted through opacity 0.55 on .queue-lane-item)");
    expect(ratioIn(pseudo!.detail)).toBeCloseTo(
      contrast(over(TXL, BG2, 0.55), over(BG3, BG2, 0.55)),
      1,
    );
  });

  it("a pseudo-element carrying its own background-image ends the walk at not-measured", () => {
    /* UI-D5, and the single most load-bearing line in `backdrop()`: a gradient
     * lives in `background-image`, so `backgroundColor` reads
     * `rgba(0, 0, 0, 0)` and compositing against whatever is further back
     * invents a measurement. A pseudo layer is no different from an element
     * layer. */
    withPseudoEngine([
      [".sep", "::before", { ...UNREADABLE_PSEUDO, backgroundImage: "linear-gradient(135deg, #000, #fff)" }],
    ]);

    const outcome = check(
      render(
        `<div style="background-color: ${rgbOf(BG3)};"><span class="sep">12s</span></div>`,
      ),
    );

    expect(outcome.findings.map((f) => f.detail).join(" ")).not.toContain("::before");

    // The positive half, on the same fixture minus the gradient: without it
    // this passes against an implementation that never reads a pseudo style.
    document.body.innerHTML = "";
    jest.restoreAllMocks();
    withLayout();
    withPseudoEngine([[".sep", "::before", UNREADABLE_PSEUDO]]);
    const composited = check(
      render(`<div style="background-color: ${rgbOf(BG3)};"><span class="sep">12s</span></div>`),
    );

    expect(composited.findings.map((f) => f.detail).join(" ")).toContain(".sep::before");
  });

  it("element pairs are measured identically whether or not the engine answers pseudo styles", () => {
    /* Mock honesty. The stub above replaces `getComputedStyle` wholesale, so
     * this asserts the element half of the answer is byte-identical to the one
     * the REAL jsdom path produces — if the stub had changed it, every
     * assertion in this block would be measuring the stub. */
    const html = laneItem("0.55");
    const real = check(render(html));
    document.body.innerHTML = "";

    withPseudoEngine([]);
    const stubbed = check(render(html));

    expect(stubbed.findings).toEqual(real.findings);
    expect(stubbed.measured).toBe(real.measured);
    expect(stubbed.kind).toBe(real.kind);
  });
});

describe("UI-D7 — a pseudo read that throws never fails the surface", () => {
  beforeEach(withLayout);

  it("returns every element pair already measured, and says what the engine said", () => {
    /* `No silent failures`: a swallowed failure here is precisely the class
     * that rule names, and the engine's own message is the only thing that
     * tells the next reader whether this is jsdom or a real browser bug. The
     * pseudo pass is abandoned for THIS CALL only — not the whole surface. */
    const message = "Not implemented: window.getComputedStyle(elt, pseudoElt)";
    const real = window.getComputedStyle.bind(window);
    jest.spyOn(window, "getComputedStyle").mockImplementation(((el: Element, pseudo?: string | null) => {
      if (pseudo === undefined || pseudo === null || pseudo === "") return real(el);
      throw new Error(message);
    }) as typeof window.getComputedStyle);

    const outcome = check(render(laneItem("0.55")));

    expect(outcome.kind).toBe(MEASURED_BAD);
    expect(outcome.measured).toBeGreaterThan(0);
    expect(outcome.findings.map((f) => f.kind)).toContain(KIND);
    expect(outcome.reason).toContain(
      `pseudo-element text could not be read on this engine (${message}), so nothing is claimed about it`,
    );
  });

  it("does not throw into the page", () => {
    /* `findUsabilityProblems` runs inside every live page `npm run visual-qa`
     * opens. A throw there is a failed surface for a reason that has nothing to
     * do with the surface. */
    const real = window.getComputedStyle.bind(window);
    jest.spyOn(window, "getComputedStyle").mockImplementation(((el: Element, pseudo?: string | null) => {
      if (pseudo === undefined || pseudo === null || pseudo === "") return real(el);
      throw new Error("engine says no");
    }) as typeof window.getComputedStyle);

    expect(() => findUsabilityProblems(render(laneItem("0.55")))).not.toThrow();
  });
});

describe("UI-D8 / UI-D10 — the report discloses what it truncated, and adds no motion", () => {
  const runner = (): string =>
    readFileSync(join(__dirname, "..", "..", "..", "scripts", "visual-qa.mjs"), "utf8");

  it("prints an overflow line when a surface has more than 3 findings", () => {
    /* The weakest test in this file, and deliberately so: the cap and the line
     * live at the top level of an .mjs that launches playwright on import, so
     * there is no function to call. Pinned at its source, as the AC9 block
     * above pins the runner's call into the check.
     *
     * What it protects: the opacity fix is expected to take surfaces from 0-1
     * findings to several, and a silent truncation at 3 makes a STRICTER check
     * look like it found less than it did. */
    const source = runner();

    expect(source).toContain(".slice(0, 3)");
    expect(source).toMatch(/more finding\(s\) — see .*summary\.json/);
    expect(source).toMatch(/usability[\s\S]{0,200}length\s*[>-]\s*3/);
  });

  it("adds no spinner, animation or timer to a non-interactive report", () => {
    /* UI-D10: there is nothing interactive on this surface — it is a terminal
     * transcript plus a JSON file — so the only way to get this wrong is to add
     * a progress animation nobody asked for. `checkResolvedContrast` is also
     * synchronous, which is why there is no loading state to design. */
    const source = readFileSync(join(__dirname, "..", "usabilityCheck.ts"), "utf8");

    expect(source).not.toMatch(/requestAnimationFrame|setInterval|@keyframes|setTimeout\s*\(/);
  });
});
