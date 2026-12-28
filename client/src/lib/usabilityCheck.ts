// used-by: client/scripts/visual-qa.mjs - visual QA runs it inside every page it opens
/**
 * Find the shapes an unusable surface takes, in rendered DOM.
 *
 * Every one of these shipped past the five-state rules and the UX gate, which
 * see only shape: the Monitor printed 62 copies of "Stage '…' ran # times…" in
 * a list with no link in it; the Memory map drew 33 records and no edge. A
 * static gate cannot see them because they appear only at production volume —
 * so this runs where production-shaped data is rendered: jest over the recorded
 * `prod-shape` fixtures (in CI), and `npm run visual-qa` inside each page.
 *
 * It flags shapes, not taste. A hit is a question for a person ("should 94 rows
 * of this be here?"); a pass is not a verdict that the surface is good.
 *
 * A list here is a run of sibling elements repeating one shape, not a `<ul>`.
 * The list checks once read `ul, ol, tbody` only, and this app renders its
 * cards as `<div>`: they saw 11 nav items on /branch-triage while the surface
 * held 224 unfilterable cards, and reported zero problems on all 19 surfaces.
 * A check that cannot see the house style is not evidence of anything.
 *
 * Deliberately import-free: `scripts/visual-qa.mjs` transpiles this file,
 * strips `^export ` and evaluates the whole module in one scope inside a
 * browser page where nothing else from the app exists. Module-scope
 * declarations survive that; an `import` does not. So the rule is no imports,
 * which is why the one predicate shared with the app is a copy (`isTabbable`
 * below) rather than a reuse.
 */

export type UsabilityProblemKind =
  | "repeated-text"
  | "dead-end-list"
  | "edgeless-graph"
  | "unfiltered-long-list"
  | "tabular-list"
  | "key-value-table"
  | "nested-boxes"
  | "scrollable-region-focusable"
  | "squeezed-text"
  | "unreadable-contrast";

export interface UsabilityProblem {
  kind: UsabilityProblemKind;
  detail: string;
}

/**
 * What the platform will hand a Tab press to, before per-element filtering.
 *
 * A corrected copy of `useDialogFocusTrap`'s `FOCUSABLE_SELECTOR`, including
 * its two recorded refinements: `[contenteditable]` is matched plain because
 * the `tabIndex >= 0` term below already excludes a non-editable one, and
 * `[tabindex]` is matched broadly and narrowed by the resolved `tabIndex`,
 * since `tabindex="-1"` is programmatically focusable but not tabbable.
 */
const FOCUSABLE_SELECTOR =
  "a[href], area[href], button, input, select, textarea, iframe, audio[controls], video[controls], [contenteditable], [tabindex]";

/**
 * Whether the platform will stop on `el` for a Tab press.
 *
 * A **copy** of `tabbableWithin`'s filter (`hooks/useDialogFocusTrap.ts`), not
 * a reuse, and deliberately so: `scripts/visual-qa.mjs` transpiles this file
 * and evaluates `findUsabilityProblems` inside a browser page where nothing
 * else from the app exists, so this module may not import. That hook is the
 * reference definition; this is the checked copy, and
 * `__tests__/usabilityCheck.test.ts` imports both and asserts they agree over
 * a fixture table so the next refinement cannot land on one side only.
 *
 * `disabled` is read as the **attribute**, never the property, because one
 * filter has to cover every tag: `<a disabled>` has no such property, and a
 * `<button>` inside `<fieldset disabled>` has it true only by way of the
 * `fieldset[disabled]` term. Reading the property reported all three of
 * `fieldset[disabled]`, `[hidden]` and `[inert]` as reachable while Chromium
 * refused focus to each, which is the whole defect this predicate fixes.
 *
 * `aria-hidden` is read on the element ITSELF rather than through `closest`,
 * matching the reference exactly; widening it here would be a new divergence
 * in the other direction.
 *
 * `isSkippedRadio` is NOT copied, and that is a decision rather than an
 * omission: a radio group is never a bounded region's only way in, and this
 * check measures whether any key reaches the region at all, not tab order.
 */
export function isTabbable(el: Element): boolean {
  return (
    el.matches(FOCUSABLE_SELECTOR) &&
    (el as HTMLElement).tabIndex >= 0 &&
    !el.hasAttribute("disabled") &&
    el.getAttribute("aria-disabled") !== "true" &&
    el.getAttribute("aria-hidden") !== "true" &&
    el.closest("fieldset[disabled]") === null &&
    el.closest("[hidden],[inert]") === null
  );
}

/**
 * WCAG 2.x AA for body text, as one exported number.
 *
 * Exported because the check and the tests that sit either side of its
 * boundary have to use the *same* threshold: two copies drift apart and then
 * neither test is about the check any more.
 */
/**
 * The same sentence this many times is a wall, whatever varies inside it.
 *
 * Exported because it is also the collapse threshold for a stack of preview
 * cards (the import confirm surface reads it): two copies of one number drift.
 */
export const REPEATED = 12;

export const CONTRAST_MIN = 4.5;

/**
 * The same, for large text — 24px, or 18.66px at weight 600 and over, which is
 * the app's own title scale (`--fs-title` 19 at 600).
 *
 * Not a loosening: WCAG 1.4.3 states this ratio for large text, and holding a
 * 19px/600 title to 4.5:1 files a finding nobody should act on. A finding
 * nobody should act on is how a real one gets read past.
 */
export const CONTRAST_MIN_LARGE = 3;

/** One colour, resolved. `a` is 0-1; `a: 0` is a pane you can see through. */
interface Rgba {
  r: number;
  g: number;
  b: number;
  a: number;
}

/**
 * A CSS colour value as RGBA, or `null` when this cannot read it.
 *
 * `null` is load-bearing and is never a default colour: a value this cannot
 * resolve must make the pair UNMEASURED, because resolving it to black would
 * be an invented measurement, and an invented measurement is the thing AC9
 * exists to stop. A browser hands `getComputedStyle` colours back as
 * `rgb()`/`rgba()` whatever the stylesheet wrote, so the forms below are what
 * is actually met; hex is read too because jsdom echoes an inline value back
 * as written.
 */
function parseCssColor(value: string | null): Rgba | null {
  const text = (value ?? "").trim().toLowerCase();
  if (text === "") return null;
  if (text === "transparent") return { r: 0, g: 0, b: 0, a: 0 };
  const hex = /^#([0-9a-f]{3,8})$/.exec(text);
  if (hex) {
    const digits = hex[1];
    if (digits.length === 3 || digits.length === 4) {
      const [r, g, b, a] = Array.from(digits, (d) => parseInt(d + d, 16));
      return { r, g, b, a: digits.length === 4 ? a / 255 : 1 };
    }
    if (digits.length === 6 || digits.length === 8) {
      const [r, g, b, a] = [0, 2, 4, 6].map((i) => parseInt(digits.slice(i, i + 2), 16));
      return { r, g, b, a: digits.length === 8 ? a / 255 : 1 };
    }
    return null;
  }
  const fn = /^rgba?\(([^)]+)\)$/.exec(text);
  if (!fn) return null;
  // Both the legacy `rgb(r, g, b)` and the modern `rgb(r g b / a)` spelling.
  const parts = fn[1].split(/[\s,/]+/).filter((part) => part !== "");
  if (parts.length < 3) return null;
  const channel = (part: string): number =>
    part.endsWith("%") ? (parseFloat(part) * 255) / 100 : parseFloat(part);
  const [r, g, b] = parts.slice(0, 3).map(channel);
  const alpha = parts[3] === undefined ? 1 : parts[3].endsWith("%") ? parseFloat(parts[3]) / 100 : parseFloat(parts[3]);
  if ([r, g, b, alpha].some((n) => !Number.isFinite(n))) return null;
  return { r, g, b, a: alpha };
}

/** `top` composited over an opaque `bottom`. */
function composite(top: Rgba, bottom: Rgba): Rgba {
  return {
    r: top.r * top.a + bottom.r * (1 - top.a),
    g: top.g * top.a + bottom.g * (1 - top.a),
    b: top.b * top.a + bottom.b * (1 - top.a),
    a: 1,
  };
}

/** WCAG 2.x relative luminance. The arithmetic `src/test/contrast.ts` holds. */
function relativeLuminance(colour: Rgba): number {
  const [r, g, b] = [colour.r, colour.g, colour.b].map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/**
 * The WCAG contrast ratio between two CSS colour values, foreground over
 * background. Returns `NaN` where either value cannot be resolved, so a caller
 * that forgets to check gets an unusable number rather than a plausible one.
 *
 * A **checked copy** of `src/test/contrast.ts`'s `contrast()`/`channels()`,
 * not a reuse, for the reason this module's header gives: `visual-qa.mjs`
 * evaluates this file inside a browser page where nothing else from the app
 * exists, and `contrast.ts` reads `index.css` through `node:fs` at module
 * load, so it cannot be imported here or there. Exactly the arrangement
 * `isTabbable` has with `tabbableWithin` above, and
 * `__tests__/resolvedContrast.test.ts` holds the two to four decimals over a
 * fixture table so the next refinement cannot land on one side only.
 */
export function contrastRatio(foreground: string, background: string): number {
  const bg = parseCssColor(background);
  const fg = parseCssColor(foreground);
  if (!bg || !fg || bg.a < 1) return NaN;
  const painted = fg.a >= 1 ? fg : composite(fg, bg);
  const [hi, lo] = [relativeLuminance(painted), relativeLuminance(bg)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** AC9's three outcomes. A boolean here is the defect; see `checkResolvedContrast`. */
export type ResolvedContrastKind = "measured-good" | "measured-bad" | "not-measured";

export interface ResolvedContrastOutcome {
  kind: ResolvedContrastKind;
  /** Why this outcome, in words a person reads. Never empty. */
  reason: string;
  /** Pairs a resolved value was actually read for. */
  measured: number;
  findings: UsabilityProblem[];
}

/**
 * Is the text painted at this size exempt under WCAG's large-text ratio?
 *
 * 24px, or 18.66px at weight 600 and over. `fontWeight` computes to a number
 * in both engines; a keyword (`bold`) is read as 700.
 */
function isLargeText(style: CSSStyleDeclaration): boolean {
  const size = parseFloat(style.fontSize);
  if (!Number.isFinite(size)) return false;
  const weight = style.fontWeight === "bold" ? 700 : parseFloat(style.fontWeight);
  return size >= 24 || (size >= 18.66 && (Number.isFinite(weight) ? weight : 400) >= 600);
}

/**
 * The resolved, painted foreground/background of every text-carrying element
 * under `root`, measured at the box the engine actually gave it.
 *
 * This is the failure class every static check passes: a surface using the
 * correct token whose resolved value is unreadable where it is painted.
 * `ts-theme` greps changed lines for colour literals and cannot see it;
 * `__tests__/themeContrast.test.ts` asserts the palette and not the
 * composition. Only the running page knows what a `color-mix` over a
 * `--bg2` panel inside a selected row actually came out as.
 *
 * **Three outcomes, never a boolean.** A pair is measured only where the
 * engine gives BOTH a resolved paint — a foreground it can read and an opaque
 * backdrop to composite it against, found by walking up through the
 * translucent layers — AND a non-zero box, since AC9 asks for the value at the
 * element's actual position and `display: none` leaves a computed colour
 * standing with nothing painted. Under jsdom neither holds: nothing is laid
 * out, and `jest.config.cjs` maps `*.css` to a style mock so no stylesheet is
 * read at all. A two-valued check there returns "good" for every surface,
 * which is a clean pass for precisely the class it exists to catch. So
 * "measured nothing" is its own answer and says why — the same distinction the
 * `scrollable-region-focusable` block below draws, and for the same reason.
 *
 * **Ancestor `opacity` is composited, not bailed on** (lg-carry-product-3030):
 * `opacity` on an ancestor fades the whole painted subtree against what is
 * behind it, and does not touch a descendant's computed `color` at all, so
 * ignoring it reported a confident, too-high ratio for every faded group. The
 * walk that finds the opaque backdrop already climbs every ancestor, so this
 * rides that same walk for free — the bail stays only for the one case a
 * composite genuinely cannot resolve (no opaque layer behind the faded
 * group), which is its own `not-measured` reason clause, not silence.
 *
 * **`::before`/`::after` text IS measured** (lg-carry-product-3030), behind a
 * one-per-call engine-capability gate — the decision this ticket settled,
 * against the alternative of a doc-comment-only bail like `background-image`
 * above: pseudo content is read by a SECOND `getComputedStyle` on the element
 * loop already running — never a second pass over the tree, and never another
 * ancestor walk, since the position each pseudo-element paints at is the one
 * already resolved for its element — so the gate costs one feature probe per
 * surface, not one per element. Where the engine cannot answer it (jsdom has no pseudo
 * support at all), the `reason` carries a fixed clause saying so, in the same
 * terms this function already uses for the `background-image` bail: a gap
 * that returns a confident number anyway is the whole class this function
 * exists to close.
 */
export function checkResolvedContrast(root: ParentNode): ResolvedContrastOutcome {
  const doc = root instanceof Document ? root : root instanceof Element ? root.ownerDocument : null;
  const view = doc?.defaultView ?? null;
  if (!view) {
    return { kind: "not-measured", reason: "the root belongs to no window, so nothing can be asked of an engine", measured: 0, findings: [] };
  }
  /** Not text a reader reads, or not text this engine paints. */
  const NOT_PAINTED_TEXT = "svg, svg *, script, style, title, option, [aria-hidden='true'], [inert]";
  /**
   * Text of an inactive control, which WCAG 1.4.3 exempts by name ("part of an
   * inactive user interface component ... no contrast requirement"). Dimming a
   * disabled button is how it says "not now", so measuring it fails every page
   * with one. Counted and said in the reason, never dropped unseen: the same
   * `disabled` reading as `isTabbable` (attribute, `aria-disabled`, a disabled
   * fieldset).
   */
  const INACTIVE_CONTROL = "[disabled], [disabled] *, [aria-disabled='true'], [aria-disabled='true'] *, fieldset[disabled] *";
  /** A real type guard, not the inline ternary `ts-organization` flags: this module imports nothing, so it cannot reach `describeError`. */
  const engineErrorMessage = (err: unknown): string => {
    if (err instanceof Error) return err.message;
    return String(err);
  };
  /**
   * Feature-detected, and `true` where it cannot be asked: jsdom 26.1.0
   * implements no `checkVisibility`, and a detector must not go silent on
   * "cannot tell" — the geometry gate below is what stands in for it there.
   */
  const shown = (el: Element): boolean =>
    typeof el.checkVisibility !== "function" ||
    el.checkVisibility({ visibilityProperty: true, opacityProperty: true });

  /** One painted layer of the chain from the document root down to an element: its own background, whether it carries an image this cannot sample, and its own `opacity`. */
  type Layer = { el: Element; bg: Rgba | null; image: boolean; opacity: number };
  /** A layer and everything outside it, innermost-first. A linked list rather than an array per element: each element's chain IS its parent's chain plus one layer. */
  type Chain = { layer: Layer; outer: Chain | null };

  /**
   * `el`'s chain, memoized, so a whole surface costs ONE `getComputedStyle`
   * per element however many foregrounds are painted at it — the element's
   * own text and each of its two pseudo-elements all read the same chain
   * (UI-D9: the pseudo pass adds no ancestor walk). `known` is the loop's own
   * style read for `el`, so the common case adds no read at all.
   */
  const chains = new Map<Element, Chain>();
  const chainOf = (el: Element, known?: CSSStyleDeclaration): Chain => {
    const cached = chains.get(el);
    if (cached) return cached;
    const style = known ?? view.getComputedStyle(el);
    const image = style.backgroundImage.trim();
    const opacity = parseFloat(style.opacity);
    const chain: Chain = {
      layer: {
        el,
        bg: parseCssColor(style.backgroundColor),
        image: image !== "" && image !== "none",
        // jsdom gives `""` for an undeclared opacity, never `"1"`, and `parseFloat("")` is NaN.
        opacity: Number.isFinite(opacity) ? opacity : 1,
      },
      outer: el.parentElement ? chainOf(el.parentElement) : null,
    };
    chains.set(el, chain);
    return chain;
  };

  /** "0.55", "0.5" (never "0.50"), "0.28" — 2 dp, trailing zeros dropped (UI-D2). */
  const formatOpacity = (o: number): string => o.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");

  const rgb = (c: Rgba): string => `rgb(${[c.r, c.g, c.b].map((v) => Math.round(v)).join(", ")})`;

  /** A partly-covered surface mid-composite: the colour where it is painted, and how much of it is. */
  type Buffer = { colour: Rgba; alpha: number };
  const CLEAR: Buffer = { colour: { r: 0, g: 0, b: 0, a: 1 }, alpha: 0 };

  /** `top` at `alpha` over a buffer that may itself be partly transparent — source-over, which `composite()` above cannot do because it assumes an opaque bottom. */
  const onto = (below: Buffer, top: Rgba, alpha: number): Buffer => {
    const total = alpha + below.alpha * (1 - alpha);
    if (total <= 0) return CLEAR;
    const mix = (t: number, b: number): number => (t * alpha + b * below.alpha * (1 - alpha)) / total;
    return {
      colour: {
        r: mix(top.r, below.colour.r),
        g: mix(top.g, below.colour.g),
        b: mix(top.b, below.colour.b),
        a: 1,
      },
      alpha: total,
    };
  };

  /**
   * The colour the engine paints at this position, for a foreground drawn
   * innermost — `null` for the background the eye compares that foreground
   * with. `inside` is every layer between the opaque `base` and the element,
   * outermost first.
   *
   * `opacity` is applied at each GROUP's own boundary, never as one
   * accumulated product onto the base. That shortcut is wrong wherever a
   * layer sits between two groups: for `opacity: .5` > opaque white >
   * `opacity: .5` > black text, the product model reports rgb(0, 0, 0) on
   * rgb(64, 64, 64) where the engine paints rgb(64, 64, 64) on
   * rgb(128, 128, 128) — the glyph composites over its own group's background
   * FIRST, and only the result is faded by the opacities outside it. It is
   * also what carries a translucent layer found inside a faded group: a
   * single opaque colour cannot hold `rgba(255, 255, 255, .5)`, and dropping
   * it reported roughly twice the painted ratio, in this ticket's own
   * false-negative direction.
   */
  const paint = (inside: Layer[], base: Rgba, fg: Rgba | null): Rgba => {
    // Each pass leaves `buf` holding the content of group `i` — its own
    // background plus everything inside it — with its OWN opacity still
    // unapplied, because that belongs to whoever composites it.
    let buf = fg ? onto(CLEAR, fg, fg.a) : CLEAR;
    for (let i = inside.length - 1; i >= 0; i -= 1) {
      const layer = inside[i];
      const inner = buf;
      buf = layer.bg && layer.bg.a > 0 ? onto(CLEAR, layer.bg, layer.bg.a) : CLEAR;
      if (inner.alpha > 0) {
        const innerOpacity = i === inside.length - 1 ? 1 : inside[i + 1].opacity;
        buf = onto(buf, inner.colour, inner.alpha * innerOpacity);
      }
    }
    if (buf.alpha <= 0) return base;
    const groupOpacity = inside.length > 0 ? inside[0].opacity : 1;
    return composite({ ...buf.colour, a: buf.alpha * groupOpacity }, base);
  };

  /**
   * Everything about where an element sits that does NOT depend on which
   * foreground is painted there: the opaque layer the composite grounds out
   * on, the layers between it and the element, the painted background, and
   * what UI-D2's parenthetical needs to name the group. Resolved once per
   * element and applied to its own text and each pseudo-element in turn.
   *
   * A layer carrying a `background-image` ends it at `"image"`, and that is
   * the single most load-bearing branch here. `backgroundColor` for an
   * element filled by a gradient is `rgba(0, 0, 0, 0)`, because the gradient
   * lives in `background-image` — so reading colours alone composites the
   * label against whatever is further back and invents a measurement for a
   * surface it never looked at. Measured against the live app:
   * `button.send-leaf` (the "Ask Baxter" send button, filled
   * `linear-gradient(135deg, var(--ac), …)` and labelled `var(--onac)`) came
   * out as rgb(12, 22, 17) on the toolbar's rgb(17, 23, 34) at 1.0:1 — a
   * confident finding about a button that is in fact perfectly readable. A
   * gradient or an image has no one colour to composite against and this
   * cannot sample the pixels, so the pair is NOT MEASURED. That is the whole
   * reason the third outcome exists.
   */
  type Position =
    | { ok: true; inside: Layer[]; base: Rgba; bg: Rgba; accumulated: number; nearestName: string; groupCount: number }
    | { ok: false; reason: "image" | "none" | "opacity-unresolved" | "transparent" };

  const resolvePosition = (el: Element, known: CSSStyleDeclaration): Position => {
    /** `el` first, the document root last. */
    const stack: Layer[] = [];
    for (let node: Chain | null = chainOf(el, known); node; node = node.outer) stack.push(node.layer);

    let accumulated = 1;
    let groupCount = 0;
    let nearestName = "";
    /** The OUTERMOST faded index: an opaque background at or inside it is itself faded, so it can never be the base (AC1). */
    let outerGroup = -1;
    stack.forEach((layer, i) => {
      if (layer.opacity >= 1) return;
      accumulated *= layer.opacity;
      groupCount += 1;
      outerGroup = i;
      if (nearestName === "") {
        const cls = (layer.el.getAttribute("class") ?? "").trim().split(/\s+/)[0];
        nearestName = cls ? `.${cls}` : layer.el.tagName.toLowerCase();
      }
    });
    // UI-D3: nothing is painted at all, which is not the same as a pair this
    // could not resolve, and must be settled before any arithmetic runs.
    if (accumulated === 0) return { ok: false, reason: "transparent" };

    // The stack in front of the nearest opaque layer is what the eye sees at
    // this position, and an image anywhere in it ends the pair. An image
    // FURTHER back than that opaque layer is hidden by it, and bailing on one
    // would be a not-measured for a pair the engine paints perfectly legibly.
    let baseIndex = -1;
    let firstOpaque = -1;
    for (let i = 0; i < stack.length; i += 1) {
      if (stack[i].image) return { ok: false, reason: "image" };
      const bg = stack[i].bg;
      if (bg && bg.a >= 1) {
        firstOpaque = i;
        break;
      }
    }
    if (firstOpaque > outerGroup) {
      baseIndex = firstOpaque;
    } else if (firstOpaque >= 0) {
      // That opaque layer is itself inside a faded group, so the group lets
      // what is behind it through: the base is the next opaque layer OUTSIDE
      // the outermost group, and an image on the way to it is in plain view.
      for (let i = outerGroup + 1; i < stack.length; i += 1) {
        if (stack[i].image) return { ok: false, reason: "image" };
        const bg = stack[i].bg;
        if (bg && bg.a >= 1) {
          baseIndex = i;
          break;
        }
      }
    }
    if (baseIndex < 0) {
      return { ok: false, reason: outerGroup >= 0 ? "opacity-unresolved" : "none" };
    }
    const base = stack[baseIndex].bg as Rgba;
    const inside = stack.slice(0, baseIndex).reverse();
    return { ok: true, inside, base, bg: paint(inside, base, null), accumulated, nearestName, groupCount };
  };

  /**
   * The foreground/background pair a text colour paints at a resolved
   * position — or the reason that position does not resolve. Shared by an
   * element's own text and a `::before`/`::after` pseudo-element at the same
   * position (R2), since both composite through the same stack.
   */
  type Resolved =
    | { ok: true; fg: Rgba; bg: Rgba; accumulated: number; nearestName: string; groupCount: number }
    | { ok: false; reason: "image" | "none" | "opacity-unresolved" | "transparent" };

  const resolveAt = (position: Position, fg: Rgba): Resolved => {
    if (!position.ok) return position;
    const { inside, base, bg, accumulated, nearestName, groupCount } = position;
    return { ok: true, fg: paint(inside, base, fg), bg, accumulated, nearestName, groupCount };
  };

  /**
   * Whether this engine can be asked for a pseudo-element's computed style,
   * probed ONCE per call (UI-D9) rather than per element — jsdom 26.1.0 does
   * not throw, it answers every such call with the element's own declaration
   * and `content === ""` (plan F2), which a real engine never returns for an
   * untouched pseudo-element (`"none"`). A probe that throws is a different
   * engine failure (UI-D7), not the jsdom case (UI-D6), and gets its own
   * clause naming what the engine said.
   */
  let pseudoCapable = false;
  let pseudoError: string | null = null;
  const probeTarget = root instanceof Element ? root : (doc?.body ?? doc?.documentElement ?? null);
  if (probeTarget) {
    try {
      pseudoCapable = view.getComputedStyle(probeTarget, "::before").content !== "";
    } catch (err) {
      pseudoError = engineErrorMessage(err);
    }
  }

  const worst = new Map<
    string,
    { count: number; ratio: number; fg: string; bg: string; floor: number; opacityNote: string }
  >();
  let measured = 0;
  let unpainted = 0;
  let unmeasured = 0;
  let opacityUnresolved = 0;
  let transparentOpacity = 0;
  let pseudoCount = 0;
  let inactive = 0;

  const opacityNoteFor = (accumulated: number, groupCount: number, nearestName: string): string => {
    if (groupCount === 0) return "";
    const fmt = formatOpacity(accumulated);
    return groupCount === 1
      ? ` (painted through opacity ${fmt} on ${nearestName})`
      : ` (painted through opacity ${fmt} — ${groupCount} groups, nearest ${nearestName})`;
  };

  /** Counts the pair, files a finding where it is unreadable, and answers whether a pair was actually measured. */
  const record = (name: string, floor: number, resolved: Resolved): boolean => {
    if (!resolved.ok) {
      if (resolved.reason === "transparent") transparentOpacity += 1;
      else if (resolved.reason === "opacity-unresolved") opacityUnresolved += 1;
      else unpainted += 1;
      return false;
    }
    measured += 1;
    const ratio = contrastRatio(rgb(resolved.fg), rgb(resolved.bg));
    if (ratio < floor) {
      const opacityNote = opacityNoteFor(resolved.accumulated, resolved.groupCount, resolved.nearestName);
      const seen = worst.get(name);
      if (!seen || ratio < seen.ratio) {
        worst.set(name, {
          count: (seen?.count ?? 0) + 1,
          ratio,
          fg: rgb(resolved.fg),
          bg: rgb(resolved.bg),
          floor,
          opacityNote,
        });
      } else {
        seen.count += 1;
      }
    }
    return true;
  };

  const firstClass = (node: Element): string => (node.getAttribute("class") ?? "").trim().split(/\s+/)[0] ?? "";

  /**
   * UI-D5: `<name>::before`, where `<name>` is the element's own first class
   * or — where it has none — its nearest classed ancestor's first class
   * followed by its own tag, so the operator finds the rule by pasting the
   * finding's name into a stylesheet search.
   */
  const pseudoNameFor = (el: Element, suffix: "::before" | "::after"): string => {
    const own = firstClass(el);
    if (own) return `.${own}${suffix}`;
    for (let anc = el.parentElement; anc; anc = anc.parentElement) {
      const cls = firstClass(anc);
      if (cls) return `.${cls} ${el.tagName.toLowerCase()}${suffix}`;
    }
    return `${el.tagName.toLowerCase()}${suffix}`;
  };

  /**
   * A `content` that generates a pseudo-element which paints no glyph.
   * Chromium answers `content: ""` with the two-character literal `""`, NOT
   * with the empty string — so a guard on `=== ""` alone let a 14px toggle
   * knob (`.gate-switch::after`, a circle with a `background` and no text)
   * through to its inherited UA `color`, and reported a confident ratio for a
   * pair with no text in it: this ticket's own defect, one code path over. A
   * census of the 26 visual-qa routes found 50 such pseudo-elements.
   */
  const GLYPHLESS_CONTENT = /^\s*(?:""|'')\s*$/;
  /** Whether the element carries a non-blank text node of its own (not a descendant's). */
  const hasOwnText = (el: Element): boolean =>
    Array.from(el.childNodes).some((node) => node.nodeType === 3 && (node.textContent ?? "").trim() !== "");

  for (const el of Array.from(root.querySelectorAll("*"))) {
    if (el.closest(NOT_PAINTED_TEXT)) continue;
    if (!shown(el)) continue;
    if (el.matches(INACTIVE_CONTROL)) {
      if (hasOwnText(el)) inactive += 1;
      continue;
    }
    const style = view.getComputedStyle(el);
    const name = firstClass(el) || el.tagName.toLowerCase();
    const floor = isLargeText(style) ? CONTRAST_MIN_LARGE : CONTRAST_MIN;
    /** Resolved at most ONCE per element, then applied to its own text and to each pseudo-element in turn (UI-D9). */
    let position: Position | null = null;
    const positionOf = (): Position => {
      position ??= resolvePosition(el, style);
      return position;
    };
    /** A box with no area is a pair this could not place, not one it measured — jsdom lays nothing out, and a collapsed element paints nothing in a browser either. */
    const sized = (): boolean => {
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    };

    if (hasOwnText(el)) {
      const fg = parseCssColor(style.color);
      if (!fg || fg.a <= 0) unpainted += 1;
      else if (!sized()) unmeasured += 1;
      else record(name, floor, resolveAt(positionOf(), fg));
    }

    if (!pseudoCapable) continue;
    for (const suffix of ["::before", "::after"] as const) {
      let pseudoStyle: CSSStyleDeclaration;
      try {
        pseudoStyle = view.getComputedStyle(el, suffix);
      } catch (err) {
        // UI-D7: abandon the pseudo pass for the rest of THIS call, never the
        // surface — every element pair already measured stands.
        pseudoCapable = false;
        pseudoError = engineErrorMessage(err);
        break;
      }
      const content = pseudoStyle.content;
      // No pseudo-element exists at all: `content: none` is the answer for 98
      // of this app's ::before/::after selectors. Counting them would inflate
      // every count with pairs nothing paints.
      if (content === "" || content === "none" || content === "normal") continue;
      const image = pseudoStyle.backgroundImage?.trim();
      if (image && image !== "none") {
        // UI-D5: a pseudo-element's own `background-image` ends the backdrop
        // walk at not-measured exactly as an element layer does — which means
        // COUNTED, so the reason tail discloses the pair. Dropping it left a
        // measured-good surface silent about pairs it never looked at (48 live
        // instances, almost all `.baxter-avatar::before`).
        unpainted += 1;
        continue;
      }
      // Not a pair at all, exactly as an element with no text node is not a
      // pair: there is a pseudo-element, but no glyph in it to read.
      if (GLYPHLESS_CONTENT.test(content)) continue;
      const fg = parseCssColor(pseudoStyle.color);
      if (!fg || fg.a <= 0) {
        unpainted += 1;
        continue;
      }
      if (!sized()) {
        unmeasured += 1;
        continue;
      }
      // The same resolution the element's own text used: a pseudo-element
      // paints at its originating element's position, through the same
      // ancestor-opacity stack (UI-D3 — an unresolvable pseudo pair is
      // counted and disclosed like any other).
      if (record(pseudoNameFor(el, suffix), floor, resolveAt(positionOf(), fg))) pseudoCount += 1;
    }
  }

  /** UI-D6 / UI-D7: a trailing clause disclosing what the pseudo pass did or could not do, never silence. */
  const pseudoClause = (): string => {
    if (pseudoError) {
      return `pseudo-element text could not be read on this engine (${pseudoError}), so nothing is claimed about it`;
    }
    if (!pseudoCapable) {
      return "pseudo-element text (::before/::after) was not read on this engine, so nothing is claimed about it";
    }
    if (pseudoCount > 0) {
      return `including ${pseudoCount} ::before/::after pair(s)`;
    }
    return "";
  };

  if (measured === 0) {
    // Said in words, because an unexplained third state reads as a bug in the
    // check rather than as an honest "I did not look". UI-D3: the
    // opacity-unresolved and fully-transparent clauses are each their own,
    // verbatim, so a grep for "opacity" over the summary finds exactly the
    // pairs the fix could not resolve.
    const why = [
      unpainted > 0 ? `${unpainted} with no resolved paint (no readable colour, or no opaque backdrop behind it)` : "",
      unmeasured > 0 ? `${unmeasured} with a zero-sized box` : "",
      opacityUnresolved > 0
        ? `${opacityUnresolved} inside an element with opacity below 1 with no opaque layer behind it, so the painted colour cannot be resolved`
        : "",
      transparentOpacity > 0 ? `${transparentOpacity} fully transparent (opacity 0), not painted at all` : "",
      inactive > 0 ? `${inactive} inside a disabled control, which WCAG 1.4.3 exempts from contrast` : "",
    ].filter((part) => part !== "");
    const base = why.length
      ? `no pair was measured: ${why.join(", ")}. Nothing is claimed about contrast on this surface.`
      : "no text-carrying element was found, so no pair was measured. Nothing is claimed about contrast on this surface.";
    const pseudo = pseudoClause();
    return {
      kind: "not-measured",
      reason: pseudo ? `${base}. ${pseudo}` : base,
      measured: 0,
      findings: [],
    };
  }
  // A page is a mix, and a real finding is not downgraded by the unmeasurable
  // elements beside it: those are already reported as not-looked-at by the
  // counts in the reason.
  const tailParts = [
    unpainted + unmeasured > 0 ? `${unpainted + unmeasured} other element(s) could not be measured` : "",
    opacityUnresolved > 0
      ? `${opacityUnresolved} inside an element with opacity below 1 with no opaque layer behind it, so the painted colour cannot be resolved`
      : "",
    transparentOpacity > 0 ? `${transparentOpacity} fully transparent (opacity 0), not painted at all` : "",
    inactive > 0 ? `${inactive} inside a disabled control, which WCAG 1.4.3 exempts from contrast` : "",
  ].filter((part) => part !== "");
  const tail = tailParts.length ? ` (${tailParts.join("; ")})` : "";
  const findings: UsabilityProblem[] = Array.from(worst, ([name, { count, ratio, fg, bg, floor, opacityNote }]) => ({
    kind: "unreadable-contrast" as const,
    detail:
      `${name.startsWith(".") ? name : `.${name}`} ×${count} paints ${fg} on ${bg} at its actual position — ` +
      `${ratio.toFixed(1)}:1, under the ${floor}:1 this text needs to be readable${opacityNote}`,
  }));
  const pseudo = pseudoClause();
  return findings.length
    ? {
        kind: "measured-bad",
        reason: `${findings.length} of ${measured} measured pair(s) resolve to an unreadable ratio${tail}${pseudo ? `. ${pseudo}` : ""}`,
        measured,
        findings,
      }
    : {
        kind: "measured-good",
        reason: `${measured} measured pair(s) all resolve at or above their WCAG ratio${tail}${pseudo ? `. ${pseudo}` : ""}`,
        measured,
        findings: [],
      };
}

export function findUsabilityProblems(root: ParentNode): UsabilityProblem[] {
  /** A list this long with nothing to click is a dead end. */
  const DEAD_END_ITEMS = 15;
  /** A list this long needs a way to narrow it. */
  const LONG_LIST = 50;
  const ACTIONABLE =
    "a[href], button, input, select, textarea, summary, [role='button'], [role='link'], [tabindex]";
  // A text field with no type attribute is a text field: the app's Input
  // primitive renders one, and missing it called a filtered list unfiltered.
  const NARROWING =
    "input:not([type]), input[type='search'], input[type='text'], select, [role='searchbox']";
  /**
   * Items that each repeat this many text fields are records, and records are
   * rows. A name and three short tags is still a list (an issue tracker's); a
   * name and four attributes is a row read across.
   */
  const TABULAR_FIELDS = 5;
  /** Controls hold labels and choices, not the item's fields. */
  const CONTROL = "button, select, textarea, option";
  const TABULAR_ITEMS = 8;
  /** Two-cell rows this many deep, with no column header, are one record's fields. */
  const KEY_VALUE_ROWS = 3;
  /**
   * A box inside this many other boxes is too deep. One card in a panel is a
   * region holding things you act on; a box inside that card is the third
   * level, where everything is a card and nothing is the hierarchy.
   */
  const NESTED_BOX_DEPTH = 2;
  /**
   * Text with less than this many ems to itself shows about eight characters.
   * Measured: the Lanes board gave a stopped ticket's title 0-5px at 1280 and
   * 47px (3.9em) at 1440, and the retired Ticket Studio's title 3.2em at 1024.
   */
  const SQUEEZED_EMS = 4;
  /** Shorter than this is a tag or a count, which may be narrow. */
  const SQUEEZED_CHARS = 8;
  /** A column this many lines deep at that width is a word or a letter per line. */
  const SQUEEZED_LINES = 3;
  /** A label cut on purpose carries its whole text in `title`; below this many ems it is still a sliver. */
  const CUT_LABEL_EMS = 2;

  const problems: UsabilityProblem[] = [];

  // A template repeated with different numbers or quoted names is still one
  // sentence to the reader, so digits and quoted words are still folded: that
  // fold is what catches the Monitor's template walls, where "Stage '…' ran #
  // times" is 58 occurrences over 37 distinct unfolded strings.
  //
  // But a folded group whose unfolded rows are EVERY ONE of them distinct was
  // never repetition — the fold manufactured it, because there the digits ARE
  // the distinguishing content. That is /branch-triage's wall of 46 branch
  // names, each naming its own ticket number, reported as one sentence said 46
  // times. So the fold decides which groups exist and this gate decides which
  // are reported: a group is reported only when at least one pair of its
  // unfolded rows is identical.
  //
  // It is exact equality rather than a ratio because the Monitor's measured
  // surpluses are 21, 36 and 10 — a margin a reader can see, and one no
  // tolerance could widen without silencing the 18-row bucket at 8 distinct.
  //
  // Weakening repeated-text this way is safe because `unfiltered-long-list`
  // and `tabular-list` still own walls of rows: a genuine wall of
  // identifier-keyed rows is caught there, by the control it lacks and the
  // fields it repeats, not by its text reading alike.
  const counts = new Map<string, { count: number; unfolded: Set<string> }>();
  for (const el of Array.from(root.querySelectorAll("li, p, td, [role='listitem']"))) {
    const unfolded = (el.textContent ?? "").replace(/\s+/g, " ").trim();
    const text = unfolded
      .replace(/(['"`])[^'"`]{1,60}\1/g, "'…'")
      .replace(/\d+(\.\d+)?/g, "#")
      .trim();
    if (text.length < 20) continue;
    const group = counts.get(text) ?? { count: 0, unfolded: new Set<string>() };
    group.count += 1;
    group.unfolded.add(unfolded);
    counts.set(text, group);
  }
  for (const [text, { count, unfolded }] of counts) {
    if (count > REPEATED && unfolded.size < count) {
      problems.push({
        kind: "repeated-text",
        detail: `${count} elements say "${text.slice(0, 80)}" — group or fold them`,
      });
    }
  }

  // Every run of repeated siblings on the page, however it is marked up. A
  // semantic list is one; so is a container whose children repeat a tag and a
  // class and each carry text. `kind` is kept because the tabular check asks a
  // question ("compare them in a table") that is already answered for a tbody.
  type ItemList = { el: Element; items: Element[]; kind: "list" | "tbody" | "group" };
  const itemLists: ItemList[] = [];

  for (const list of Array.from(root.querySelectorAll("ul, ol, tbody"))) {
    itemLists.push({
      el: list,
      items: Array.from(list.children).filter((c) => c.tagName === "LI" || c.tagName === "TR"),
      kind: list.tagName === "TBODY" ? "tbody" : "list",
    });
  }

  // The smallest run any check below cares about; under it there is nothing to
  // find and the grouping is not worth doing.
  const MIN_RUN = TABULAR_ITEMS;
  for (const container of Array.from(root.querySelectorAll("*"))) {
    // Not inside a drawing. A graph's 50 edges are siblings repeating one shape
    // and none of them is clickable, which reads as a dead-end list of 50 items
    // — the memory map tripped exactly this. What an `<svg>` is missing is a
    // different question, and `edgeless-graph` below already asks it.
    if (container.closest("svg")) continue;
    const children = Array.from(container.children);
    if (children.length < MIN_RUN) continue;
    const runs = new Map<string, Element[]>();
    for (const child of children) {
      // The pass above owns these; counting them again would double-report.
      if (child.tagName === "LI" || child.tagName === "TR") continue;
      // The first class is the block in this tree's naming, so a card and a
      // selected card group together while a card and a toolbar do not. An
      // unclassed run is layout, not a list.
      const block = (child.getAttribute("class") ?? "").trim().split(/\s+/)[0];
      if (!block) continue;
      if (((child.textContent ?? "").trim()) === "") continue;
      const signature = `${child.tagName}.${block}`;
      const run = runs.get(signature);
      if (run) run.push(child);
      else runs.set(signature, [child]);
    }
    for (const items of runs.values()) {
      if (items.length >= MIN_RUN) itemLists.push({ el: container, items, kind: "group" });
    }
  }

  for (const { el: list, items } of itemLists) {
    if (items.length > DEAD_END_ITEMS && !items.some((item) => item.matches(ACTIONABLE) || item.querySelector(ACTIONABLE))) {
      problems.push({
        kind: "dead-end-list",
        detail: `a list of ${items.length} items with nothing to click in any of them`,
      });
    }
    if (items.length > LONG_LIST) {
      let scope: Element | null = list;
      let narrowed = false;
      for (let depth = 0; scope && depth < 4 && !narrowed; depth++) {
        narrowed = scope.querySelector(NARROWING) !== null;
        scope = scope.parentElement;
      }
      if (!narrowed) {
        problems.push({
          kind: "unfiltered-long-list",
          detail: `a list of ${items.length} items with no search or filter near it`,
        });
      }
    }
  }

  // A list item's shape is the sequence of elements that hold its text. When
  // most items share one shape of several fields, the reader is comparing the
  // same attributes down the page — that is a table without its columns.
  //
  // A board lane (`data-board-lane`) and a tree (`role="tree"`) are the
  // exceptions: their items share a shape by design, and each is the layout
  // CLAUDE.md prescribes for its question, "what stage is each item in?" for
  // the board and "what belongs under what?" for the tree. The other list
  // checks still apply to both.
  for (const { el: list, items, kind } of itemLists) {
    // A tbody is already the table this check would ask for.
    if (kind === "tbody") continue;
    if (list.closest("[data-board-lane], [role='tree']")) continue;
    if (items.length < TABULAR_ITEMS) continue;
    const shapes = new Map<string, number>();
    for (const item of items) {
      if (item.querySelector("ul, ol, table")) continue;
      const fields = [item, ...Array.from(item.querySelectorAll("*"))].filter(
        (el) =>
          !el.closest(CONTROL) &&
          Array.from(el.childNodes).some((n) => n.nodeType === 3 && (n.textContent ?? "").trim() !== ""),
      );
      if (fields.length < TABULAR_FIELDS) continue;
      const shape = fields.map((el) => `${el.tagName}.${el.getAttribute("class") ?? ""}`).join("|");
      shapes.set(shape, (shapes.get(shape) ?? 0) + 1);
    }
    const common = Math.max(0, ...shapes.values());
    if (common >= TABULAR_ITEMS && common >= items.length * 0.8) {
      problems.push({
        kind: "tabular-list",
        detail: `${common} list items repeat the same ${TABULAR_FIELDS}+ fields — compare them in a table`,
      });
    }
  }

  // Label/value rows with no column header describe one record: a <dl>.
  for (const table of Array.from(root.querySelectorAll("table"))) {
    const rows = Array.from(table.querySelectorAll("tr"));
    const headed = rows.some((row) => Array.from(row.children).every((cell) => cell.tagName === "TH"));
    if (rows.length >= KEY_VALUE_ROWS && !headed && rows.every((row) => row.children.length === 2)) {
      problems.push({
        kind: "key-value-table",
        detail: `a ${rows.length}-row table of label/value pairs — one record's fields belong in a <dl>`,
      });
    }
  }

  // One fact about the document, asked once: is there a layout engine here at
  // all? Not "does this element measure zero", which cannot tell a browser
  // that lays nothing out from a browser that lays out a hidden element — the
  // body is laid out whatever any one region reports. Both checks below need
  // it, and both need the same answer: a sweep where half the elements are
  // measured and half are read off declarations is two checks, not one.
  const doc = root instanceof Document ? root : root instanceof Element ? root.ownerDocument : null;
  const view = doc?.defaultView ?? null;
  const body = doc?.body ?? null;
  const laidOut = Boolean(body && view && body.getBoundingClientRect().width > 0);

  // Boxes inside boxes inside boxes. A box is a block that draws its own edge:
  // rounded, with a border on three sides or a fill of its own. Controls draw
  // edges too but are not regions, so they are left out, as are blocks too small
  // to be one. It needs computed styles and layout, which only a browser has;
  // under jsdom nothing is laid out, so there is nothing to measure and the
  // check stands aside rather than call every element flat.
  // (`view` again because `laidOut` is a boolean and does not narrow it.)
  if (laidOut && view) {
    const CLEAR = /^(transparent|rgba\([^)]*,\s*0\))$/;
    const NOT_A_REGION = "button, input, select, textarea, a, img, code, pre, kbd, label, svg, svg *";
    const isBox = (el: Element): boolean => {
      if (el.matches(NOT_A_REGION)) return false;
      const style = view.getComputedStyle(el);
      if (style.display === "inline" || style.display === "contents" || style.visibility === "hidden") return false;
      // Written as "not at least 4" so an unset radius (NaN) is square, not a box.
      if (!(parseFloat(style.borderTopLeftRadius) >= 4)) return false;
      const rect = el.getBoundingClientRect();
      if (rect.width < 120 || rect.height < 24) return false;
      const edges = (["Top", "Right", "Bottom", "Left"] as const).filter(
        (side) =>
          parseFloat(style.getPropertyValue(`border-${side.toLowerCase()}-width`)) >= 1 &&
          style.getPropertyValue(`border-${side.toLowerCase()}-style`) !== "none" &&
          !CLEAR.test(style.getPropertyValue(`border-${side.toLowerCase()}-color`)),
      ).length;
      return edges >= 3 || (style.backgroundColor !== "" && !CLEAR.test(style.backgroundColor));
    };
    const boxes = new Set(Array.from(root.querySelectorAll("*")).filter(isBox));
    const deep = new Map<string, number>();
    for (const box of boxes) {
      let depth = 0;
      for (let up = box.parentElement; up; up = up.parentElement) if (boxes.has(up)) depth++;
      if (depth < NESTED_BOX_DEPTH) continue;
      const name = (box.getAttribute("class") ?? "").trim().split(/\s+/)[0] || box.tagName.toLowerCase();
      deep.set(name, (deep.get(name) ?? 0) + 1);
    }
    if (deep.size > 0) {
      const total = Array.from(deep.values()).reduce((sum, n) => sum + n, 0);
      const names = Array.from(deep.entries())
        .sort((a, b) => b[1] - a[1])
        .slice(0, 3)
        .map(([name, n]) => `.${name} ×${n}`)
        .join(", ");
      problems.push({
        kind: "nested-boxes",
        detail: `${total} ${total === 1 ? "box sits" : "boxes sit"} inside two or more others (${names}) — keep one bordered level per region; make the inner ones rows`,
      });
    }
  }

  // A height-bounded region with a scrolling overflow that neither takes focus
  // nor holds anything that can: the scrollbar is visible and no key moves it,
  // because the arrow keys, Page Up/Down and Home/End scroll whichever
  // scrollable ancestor *has* focus. axe-core's `scrollable-region-focusable`
  // rule and WCAG 2.1.1 are about this, and a screenshot review passes it
  // because the reviewer already has a mouse.
  //
  // The branch below turns on whether a layout engine exists, not on what one
  // element measures. Where there is one, two things are asked of the region
  // and both are the engine's answer rather than the stylesheet's: does it
  // actually clip, on an axis that actually scrolls (axe-core's own test,
  // asked per axis — `scrollHeight > clientHeight` where the vertical axis has
  // a scrollbar, `scrollWidth > clientWidth` where the horizontal one does,
  // since a region clipped sideways is reachable by no key either, which
  // `nested-boxes` above precedents by reading geometry rather than
  // declarations), and does the browser render it at all. A declared bound is
  // no evidence there: `getComputedStyle().height` is the *used* height in px
  // for every laid-out element, so "height is not none/auto" is true almost
  // everywhere, and reading it as a bound reported 51 findings over 24 sandbox
  // surfaces every one of which had `scrollHeight === clientHeight`.
  //
  // The other side is "no layout engine (jsdom)", not "this element happens to
  // measure zero". There nothing is laid out and no stylesheet is read, both
  // geometries are 0 and there is no overflow to measure, so the declared
  // bound is all there is: take it, but require the region to hold something
  // rendered, since an empty 0-height box clips nothing. Like `nested-boxes`
  // it stands aside where there is nothing to read at all.
  if (view) {
    /** No height at all to exceed, so nothing is clipped and nothing scrolls. */
    const UNBOUND = new Set(["", "none", "auto"]);
    const SCROLLS = new Set(["auto", "scroll"]);
    /** An empty box carries no text a key would be needed to reach. */
    const renders = (el: Element): boolean =>
      el.children.length > 0 || (el.textContent ?? "").trim() !== "";
    /**
     * Does the browser render this region — asked of the browser, because
     * geometry cannot answer it. A **closed** `<details>` holding a bounded
     * pane reports clientHeight 60 / scrollHeight 1440, laid out and clipping,
     * the same numbers as the open one
     * (`scripts/probe-scrollable-region.mjs` measures both). `display: none`
     * on an ancestor is the opposite trap: geometry is 0 while
     * `getComputedStyle` still reports the *computed* `max-height` and
     * `overflow`, so a declaration-reading check names a region that clips
     * nothing.
     *
     * `visibilityProperty` is load-bearing rather than decorative: the bare
     * call returns `true` for a `visibility: hidden` pane and the option makes
     * it `false`. Feature-detected because jsdom 26.1.0 implements no
     * `checkVisibility`, and where it cannot be asked the answer is `true`: a
     * detector whose job is to report must never go silent on "cannot tell".
     */
    const rendered = (el: Element): boolean =>
      typeof el.checkVisibility !== "function" || el.checkVisibility({ visibilityProperty: true });
    /**
     * Does *this* axis have a scrollbar — the question each geometry
     * comparison below has to be gated on, because the admission test above
     * takes either axis and a region bounded sideways is not thereby bounded
     * downwards. `hidden`, `clip` and `visible` are the three spellings of
     * "no scrollbar here", so a 1440px `scrollHeight` under `overflow-y:
     * hidden` is content cut off rather than content a key could reach.
     *
     * The per-axis computed property answers it wherever there is one, which
     * in a browser is always: Chromium expands the shorthand, so
     * `overflow-x: auto; overflow-y: hidden` computes `overflowX` `"auto"`
     * and `overflowY` `"hidden"` and the fallback below never runs.
     */
    const axisScrolls = (style: CSSStyleDeclaration, axis: "x" | "y"): boolean => {
      const own = axis === "x" ? style.overflowX : style.overflowY;
      if (own !== "") return SCROLLS.has(own);
      // Only reachable under jsdom 26.1.0, which expands nothing: `overflow:
      // auto hidden` computes the shorthand to `"auto hidden"` with BOTH axis
      // properties `""`. Hence the per-axis *word* rather than the shorthand
      // as one value — `SCROLLS.has("auto hidden")` is false, which would read
      // both axes as unscrollable in the one engine this arm exists for. One
      // word applies to both axes; two are `[x, y]`.
      const words = style.overflow.trim().split(/\s+/);
      return SCROLLS.has((axis === "x" ? words[0] : (words[1] ?? words[0])) ?? "");
    };
    for (const el of Array.from(root.querySelectorAll("*"))) {
      const style = view.getComputedStyle(el);
      if (![style.overflow, style.overflowX, style.overflowY].some((value) => SCROLLS.has(value))) continue;
      if (laidOut) {
        const clipsVertically = axisScrolls(style, "y") && el.scrollHeight > el.clientHeight;
        const clipsHorizontally = axisScrolls(style, "x") && el.scrollWidth > el.clientWidth;
        if (!clipsVertically && !clipsHorizontally) continue;
        if (!rendered(el)) continue;
      } else {
        if (UNBOUND.has(style.maxHeight) && UNBOUND.has(style.height)) continue;
        if (!renders(el)) continue;
      }
      if (isTabbable(el)) continue;
      if (Array.from(el.querySelectorAll(FOCUSABLE_SELECTOR)).some(isTabbable)) continue;
      const name = (el.getAttribute("class") ?? "").trim().split(/\s+/)[0] || el.tagName.toLowerCase();
      problems.push({
        kind: "scrollable-region-focusable",
        detail: `.${name} clips its content and scrolls, but neither it nor anything inside it can take focus — no key reaches it`,
      });
    }
  }

  // Text left almost no width: cut to a few letters, or wrapped to a word per
  // line. It takes layout to see, so like `nested-boxes` it stands aside in jsdom.
  if (laidOut && view) {
    const shown = (el: Element): boolean =>
      typeof el.checkVisibility !== "function" ||
      el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
    const blocks = new Set<Element>();
    for (const el of Array.from(root.querySelectorAll("*"))) {
      if (el.closest("svg, script, style, option, [aria-hidden='true'], [inert]")) continue;
      const own = Array.from(el.childNodes).some(
        (node) => node.nodeType === 3 && (node.textContent ?? "").trim() !== "",
      );
      if (!own) continue;
      // An inline box has no width of its own; its block is what was squeezed.
      let block: Element = el;
      while (block.parentElement && view.getComputedStyle(block).display === "inline") block = block.parentElement;
      blocks.add(block);
    }
    const squeezed = new Map<string, { count: number; narrowest: number }>();
    for (const el of blocks) {
      if ((el.textContent ?? "").trim().length < SQUEEZED_CHARS || !shown(el)) continue;
      const style = view.getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      // The visually-hidden idiom: 1px on purpose, for a screen reader.
      if (style.position === "absolute" && rect.width <= 1) continue;
      const width = Math.max(0, rect.width - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0));
      const fontSize = parseFloat(style.fontSize) || 16;
      if (width >= SQUEEZED_EMS * fontSize) continue;
      // The text's own line boxes, not the element's height: a table cell is as
      // tall as its row.
      const range = doc?.createRange();
      range?.selectNodeContents(el);
      const rects = range && typeof range.getClientRects === "function" ? Array.from(range.getClientRects()) : [];
      const lines = new Set(rects.filter((line) => line.width > 0).map((line) => Math.round(line.top))).size;
      const text = (el.textContent ?? "").trim();
      if (el.getAttribute("title") === text && lines < SQUEEZED_LINES && width >= CUT_LABEL_EMS * fontSize) continue;
      const cut = el.scrollWidth > el.clientWidth + 1;
      if (!cut && lines < SQUEEZED_LINES) continue;
      const name = (el.getAttribute("class") ?? "").trim().split(/\s+/)[0] || el.tagName.toLowerCase();
      const seen = squeezed.get(name) ?? { count: 0, narrowest: width };
      squeezed.set(name, { count: seen.count + 1, narrowest: Math.min(seen.narrowest, width) });
    }
    for (const [name, { count, narrowest }] of squeezed) {
      problems.push({
        kind: "squeezed-text",
        detail: `.${name} ×${count} has as little as ${Math.round(narrowest)}px for its text — a few letters, or a word per line`,
      });
    }
  }

  // The resolved, painted foreground/background of every text-carrying element.
  // Only its measured-bad outcome is a finding: a not-measured one is an
  // honest "I did not look", and filing it here would turn every jsdom
  // prod-shape surface red for a reason no implementer can fix. The three-valued
  // outcome itself is read by `scripts/visual-qa.mjs`, which runs this module in
  // a real page where there IS something to measure, and reports the third state
  // rather than letting it read as a pass.
  problems.push(...checkResolvedContrast(root).findings);

  for (const svg of Array.from(root.querySelectorAll("svg"))) {
    const nodes = svg.querySelectorAll("[role='button']").length;
    const edges = svg.querySelectorAll("line, path").length;
    if (nodes >= 5 && edges === 0) {
      problems.push({
        kind: "edgeless-graph",
        detail: `a graph of ${nodes} nodes with no edges — it shows nothing a list would not`,
      });
    }
  }

  return problems;
}
