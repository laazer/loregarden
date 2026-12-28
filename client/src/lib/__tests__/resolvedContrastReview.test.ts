/**
 * lg-carry-product-3030 — architecture review (run_efc9a9).
 *
 * Three defects in `checkResolvedContrast`'s opacity/pseudo pass, all three
 * reachable from the same root cause: the `::before`/`::after` branch is a
 * copy of the element branch rather than the same code, and `resolveAt`
 * collapses the layer stack it found inside a faded group to a single opaque
 * colour, discarding everything that was not opaque.
 *
 * Each test states the criterion it pins. All three fail at 58c77502f.
 */

import { checkResolvedContrast } from "../usabilityCheck";

function render(html: string): HTMLElement {
  const root = document.createElement("div");
  root.innerHTML = html;
  document.body.appendChild(root);
  return root;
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
    getPropertyValue: (name: string) => merged[name] ?? "",
  } as unknown as CSSStyleDeclaration;
}

/** Element-style reads — the ancestor walks, which is what UI-D9 counts. */
let elementReads = 0;

/**
 * An engine that can answer a pseudo query, as `resolvedContrastOpacity.test.ts`
 * stubs it; element styles still come from the real jsdom.
 */
function withPseudoEngine(rules: [string, string, Record<string, string>][]): void {
  const proto = Element.prototype as unknown as { checkVisibility?: () => boolean };
  proto.checkVisibility = () => true;
  const real = window.getComputedStyle.bind(window);
  elementReads = 0;
  jest.spyOn(window, "getComputedStyle").mockImplementation(((el: Element, pseudo?: string | null) => {
    if (pseudo === undefined || pseudo === null || pseudo === "") {
      elementReads += 1;
      return real(el);
    }
    const hit = rules.find(([selector, name]) => name === pseudo && el.matches(selector));
    return declaration(hit ? hit[2] : {});
  }) as typeof window.getComputedStyle);
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue({ width: 320, height: 40, top: 12, left: 8 } as DOMRect);
}

afterEach(() => {
  jest.restoreAllMocks();
  delete (Element.prototype as unknown as { checkVisibility?: () => boolean }).checkVisibility;
  document.body.innerHTML = "";
});

/** A faded group with a nested wrapper, so an ancestor walk is measurable. */
const FADED_ROW =
  `<div style="background-color: rgb(24, 32, 46);">` +
  `<div class="queue-lane-item" style="opacity: 0.55; background-color: rgb(33, 43, 59);">` +
  `<div class="queue-lane-item-copy">` +
  `<span class="queue-lane-item-sub" style="color: rgb(148, 146, 133);">4 running</span>` +
  `</div></div></div>`;

describe("UI-D9 — the pseudo read adds no DOM traversal", () => {
  it("costs one style read per pseudo-element, not another ancestor walk each", () => {
    /* UI-D9, verbatim: "it is a second `getComputedStyle` on the element loop
     * already running". It is not: the pseudo branch calls `resolveAt` again,
     * which re-walks every ancestor through `opacityInfo` and up to two more
     * `backdropStep` passes — per pseudo, so up to four extra ancestor walks
     * per element. The fix is to resolve the element's position ONCE per
     * element (opacity stack and backdrop are both foreground-independent)
     * and apply each foreground to it. */
    withPseudoEngine([]);
    checkResolvedContrast(render(FADED_ROW));
    const withoutContent = elementReads;

    jest.restoreAllMocks();
    document.body.innerHTML = "";
    withPseudoEngine([
      [".queue-lane-item-sub", "::before", { content: "'· '", color: "rgb(148, 146, 133)" }],
      [".queue-lane-item-sub", "::after", { content: "'· '", color: "rgb(148, 146, 133)" }],
    ]);
    checkResolvedContrast(render(FADED_ROW));

    // Two pseudo-elements carrying content may cost at most the two pseudo
    // style reads themselves; those are not element reads, so the element
    // read count must not move at all.
    expect(elementReads).toBeLessThanOrEqual(withoutContent);
  });
});

describe("UI-D5 — a pseudo-element's own background-image ends the walk at not-measured", () => {
  it("discloses the bailed pseudo pair in `reason`, exactly as an element layer is", () => {
    /* UI-D5: "A pseudo-element carrying its own `background-image` ends the
     * backdrop walk at not-measured, exactly as an element layer does." An
     * element layer increments the unmeasured count and is disclosed in the
     * tail; the pseudo branch `continue`s and is counted nowhere, so the pair
     * vanishes — the silence this ticket exists to remove. */
    withPseudoEngine([]);
    checkResolvedContrast(render(FADED_ROW));
    expect(elementReads).toBeGreaterThan(0);

    jest.restoreAllMocks();
    document.body.innerHTML = "";
    withPseudoEngine([
      [
        ".queue-lane-item-sub",
        "::before",
        { content: "'· '", backgroundImage: "linear-gradient(90deg, #000, #fff)" },
      ],
    ]);
    const outcome = checkResolvedContrast(render(FADED_ROW));

    expect(outcome.reason).toContain("could not be measured");
  });
});

describe("AC1 / UI-D1 — the composite must use the layers it found inside the group", () => {
  it("composites a translucent background that sits inside the faded group", () => {
    /* `resolveAt` keeps only an OPAQUE colour from the walk inside the group
     * and throws the rest away (`backdropStep` returns "none" and its `layers`
     * array is discarded), so a faded element whose own background is
     * `rgba(...)` is measured against the layer BEHIND the group instead.
     *
     * Here: `rgba(255, 255, 255, 0.5)` on a 0.5-opacity group over opaque
     * black. The painted background is white at an effective 0.25 over black
     * = rgb(64, 64, 64); the glyph is rgb(200, 200, 200) at 0.5 over black =
     * rgb(100, 100, 100). The check reports rgb(0, 0, 0) as the background and
     * so 3.5:1 instead of ~1.7:1 — over-reporting contrast, which is the
     * false-negative direction this ticket was filed to close. Note that the
     * code this replaced composited the same translucent layer correctly;
     * only pairs inside an opacity group lose it.
     *
     * The ratio is unreconcilable with `index.css` from the finding text
     * (UI-D1) because a declared layer is missing from it. */
    withPseudoEngine([]);
    const outcome = checkResolvedContrast(
      render(
        `<div style="background-color: rgb(0, 0, 0);">` +
          `<div class="faded" style="opacity: 0.5; background-color: rgba(255, 255, 255, 0.5);">` +
          `<span class="inner" style="color: rgb(200, 200, 200);">4 running</span>` +
          `</div></div>`,
      ),
    );

    expect(outcome.findings.map((f) => f.detail).join(" ")).toContain("on rgb(64, 64, 64)");
  });
});
