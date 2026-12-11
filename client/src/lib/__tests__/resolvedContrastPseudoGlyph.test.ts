/**
 * lg-carry-product-3030, visual_qa review: the two things the pseudo pass does
 * with a pseudo-element that paints NO GLYPH.
 *
 * Both are measured facts about the engine the check actually runs in, not
 * reasoning about it. A real-Chromium census over all 26 `visual-qa` routes on
 * a snapshot sandbox found **50 pseudo-elements declaring `content: ""`** and
 * four distinct names (`.baxter-avatar::before` ×46,
 * `.gate-switch::after` ×2, `.baxter-chat-hero-avatar::before`/`::after`).
 * On `/studio/gates`, FOUR of four pseudo-elements carrying any `content` at
 * all are glyph-less decoration. Chromium returns the two-character literal
 * `""` from `getComputedStyle(el, '::after').content` for `content: ""` — NOT
 * the empty string the implementation's guard tests for.
 *
 * G1. `.gate-switch::after` (`components/studio/WorkspaceGatesPanel.css:178`)
 * is a toggle KNOB: `content: ""`, a 14px circle, `background: var(--onac)`.
 * It paints no text. The check reports it as
 *   `.gate-switch::after ×2 paints rgb(255, 255, 255) on rgb(111, 174, 143)
 *    at its actual position — 2.6:1, under the 4.5:1 this text needs to be
 *    readable`
 * on the live surface. The arithmetic is right and the finding is wrong:
 * rgb(255, 255, 255) is the UA's `fieldtext` colour on an `<input>`, and
 * `index.css` defines NO white token (`--tx` is `#f0efe8`), so the operator
 * cannot reconcile the foreground with the token table from the finding text
 * (UI-D1), and the rule UI-D5 promises paste-and-search will find paints no
 * glyph to recolour. This is the defect this ticket was filed for — a
 * confident number about a pair nobody looked at — one code path over, and the
 * one UI-D3's own rationale names: "a confident 1.0:1 finding about invisible
 * text would send the operator hunting a contrast bug nobody can see".
 *
 * G2. The other 48 are dropped by the pseudo loop's `background-image` branch
 * with `continue`: no counter, no `reason` clause, nothing. UI-D5 says such a
 * pair "ends the backdrop walk at not-measured, exactly as an element layer
 * does", and an element layer increments the count the `reason` tail reports.
 * `home` comes back `measured-good` with 268 pairs and says nothing about the
 * two it declined to look at, and UI-D6's "including N ::before/::after
 * pair(s)" counts only the ones it DID read — so the silence reads as a pass.
 */

import * as usabilityCheck from "../usabilityCheck";

const KIND = "unreadable-contrast";

interface ContrastOutcome {
  kind: string;
  reason: string;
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

/** jsdom lays nothing out, so the geometry gate needs a box to pass. */
function withLayout(): void {
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue({ width: 320, height: 40, top: 12, left: 8 } as DOMRect);
}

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

type PseudoRule = [string, string, Record<string, string>];
const restore: (() => void)[] = [];

/**
 * An engine that answers pseudo-element styles. Element styles still come from
 * the real jsdom, so only the one call jsdom cannot answer is stubbed.
 */
function withPseudoEngine(rules: PseudoRule[]): void {
  const proto = Element.prototype as unknown as { checkVisibility?: () => boolean };
  if (typeof proto.checkVisibility !== "function") {
    proto.checkVisibility = () => true;
    restore.push(() => {
      delete proto.checkVisibility;
    });
  }
  const real = window.getComputedStyle.bind(window);
  jest.spyOn(window, "getComputedStyle").mockImplementation(((el: Element, pseudo?: string | null) => {
    if (pseudo === undefined || pseudo === null || pseudo === "") return real(el);
    const hit = rules.find(([selector, name]) => name === pseudo && el.matches(selector));
    return declaration(hit ? hit[2] : {});
  }) as typeof window.getComputedStyle);
}

afterEach(() => {
  jest.restoreAllMocks();
  while (restore.length > 0) restore.pop()!();
  document.body.innerHTML = "";
});

/** The live knob, as `WorkspaceGatesPanel.css:165-197` paints it. */
const KNOB_HTML =
  `<div style="background-color: rgb(17, 23, 34);">` +
  `<input class="gate-switch" type="checkbox" checked ` +
  `style="background-color: rgb(111, 174, 143); color: rgb(255, 255, 255);">` +
  `</div>`;
/** What Chromium returns for the knob's `content: ""` — a quoted empty string. */
const EMPTY_CONTENT = '""';

describe("UI-D1 / UI-D5 — a pseudo-element that paints no glyph is not text", () => {
  beforeEach(withLayout);

  it("reports no unreadable-contrast finding for a decorative `content: \"\"` knob", () => {
    /* The smallest wrong implementation this kills: guarding only on
     * `content === ""`. Chromium never returns that for `content: ""`; it
     * returns the two quote characters, so the guard passes the knob straight
     * through to `pseudoStyle.color` — a colour no rule on the pseudo sets. */
    withPseudoEngine([[".gate-switch", "::after", { content: EMPTY_CONTENT, backgroundColor: "rgb(12, 22, 17)" }]]);

    const outcome = check(render(KNOB_HTML));

    expect(outcome.findings.map((f) => f.detail).join(" ")).not.toContain(".gate-switch::after");
    expect(outcome.findings.filter((f) => f.kind === KIND)).toHaveLength(0);
  });

  it("still measures a pseudo-element that DOES paint a glyph", () => {
    /* The positive control, on the same harness: without it the assertion
     * above is satisfied by an implementation that reads no pseudo at all, and
     * AC2's measuring branch would be silently undone. */
    withPseudoEngine([[".sep", "::before", { content: "'· '", color: "rgb(120, 120, 120)" }]]);

    const outcome = check(
      render(`<div style="background-color: rgb(130, 130, 130);"><span class="sep">12s</span></div>`),
    );

    expect(outcome.findings.map((f) => f.detail).join(" ")).toContain(".sep::before");
  });

  it("discloses a pseudo pair declined for its own background-image instead of dropping it", () => {
    /* UI-D5: "A pseudo-element carrying its own `background-image` ends the
     * backdrop walk at not-measured, exactly as an element layer does." An
     * element layer increments the count the `reason` tail reports; this path
     * increments nothing, so a `measured-good` surface says nothing about the
     * pairs it declined to look at. 48 live instances across the 26 routes. */
    withPseudoEngine([
      [".baxter-avatar", "::before", { content: EMPTY_CONTENT, backgroundImage: "linear-gradient(135deg, #6fae8f, #111722)" }],
    ]);

    const outcome = check(
      render(
        `<div style="background-color: rgb(17, 23, 34);">` +
          `<span class="baxter-avatar"></span>` +
          `<p class="prose" style="color: rgb(240, 240, 240);">readable text</p>` +
          `</div>`,
      ),
    );

    expect(outcome.measured).toBeGreaterThan(0);
    expect(outcome.reason).toMatch(/could not be measured/);
  });
});
