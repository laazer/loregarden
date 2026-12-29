/**
 * What a class's stylesheet rules say about how its text fits: the CSS half of
 * the text-overflow gate.
 *
 * A class's style is the union of every rule whose selector ends in exactly
 * `.that-class` (ancestors allowed, any @media). State selectors (`:hover`),
 * pseudo-elements and compound selectors (`.a.b`) are left out: they apply only
 * sometimes, and a box that clips on hover still overflows the rest of the time.
 * Values are kept as sets, so a box counts as bounded if any rule bounds it —
 * the gate would rather miss a conditional overflow than accuse a sound box.
 *
 * Rules that reach a child by position or tag (`.row > :last-child`) are kept
 * apart and laid over that union: they outrank a lone class, so what they set
 * replaces it (text_overflow_positions.cjs).
 */

const fs = require("fs");

const { applies, childRule } = require("./text_overflow_positions.cjs");

/** The selector's last compound, split at top-level combinators. */
function lastCompound(selector) {
  let depth = 0;
  let start = 0;
  for (let i = 0; i < selector.length; i += 1) {
    const ch = selector[i];
    if (ch === "(" || ch === "[") depth += 1;
    else if (ch === ")" || ch === "]") depth -= 1;
    else if (depth === 0 && /[\s>+~]/.test(ch)) start = i + 1;
  }
  return selector.slice(start).trim();
}

/** The one class a selector styles unconditionally, or null. */
function classOf(selector) {
  const match = /^\.([A-Za-z_][\w-]*)$/.exec(lastCompound(selector));
  return match ? match[1] : null;
}

/** A rule for a <select> (by element, or a `*-select` class): the control clips its own value. */
function isSelectRule(rule) {
  return rule.selectors.every((sel) => /(?:^select\b|[.-]select\b)/.test(lastCompound(sel)));
}

function inKeyframes(node) {
  for (let parent = node.parent; parent; parent = parent.parent) {
    if (parent.type === "atrule" && /keyframes$/i.test(parent.name)) return true;
  }
  return false;
}

function addDecl(style, prop, value) {
  const key = prop.toLowerCase();
  if (!style.has(key)) style.set(key, new Set());
  style.get(key).add(value.trim().toLowerCase());
}

function newStyle() {
  return new Map();
}

function mergeInto(target, source) {
  for (const [prop, values] of source) {
    for (const value of values) addDecl(target, prop, value);
  }
}

const any = (style, prop, test) => [...(style.get(prop) ?? [])].some(test);

/** `flex: none`, `flex: 0 0 auto`, `flex-shrink: 0`: the box keeps its max-content width. */
function cannotShrink(style) {
  if (any(style, "flex-shrink", (v) => /^0(?:\.0+)?$/.test(v))) return true;
  return any(style, "flex", (v) => {
    if (v === "none") return true;
    const parts = v.split(/\s+/);
    return parts.length >= 2 && /^\d*\.?\d+$/.test(parts[0]) && /^0(?:\.0+)?$/.test(parts[1]);
  });
}

/** Some rule lets it shrink, so a `flex: none` beside it is overridden or holds only in some layout. */
function mayShrink(style) {
  if (any(style, "flex-shrink", (v) => Number(v) > 0)) return true;
  return any(style, "flex", (v) => {
    const parts = v.split(/\s+/);
    if (v === "auto" || v === "initial") return true;
    return /^\d*\.?\d+$/.test(parts[0]) && !(parts.length >= 2 && Number(parts[1]) === 0);
  });
}

function noWrap(style) {
  return (
    any(style, "white-space", (v) => /^(?:nowrap|pre)$/.test(v)) ||
    any(style, "text-wrap", (v) => v === "nowrap") ||
    any(style, "text-wrap-mode", (v) => v === "nowrap")
  );
}

/** The inline-axis overflow keyword of every `overflow`/`overflow-x` value. */
function inlineOverflow(style) {
  const out = [];
  for (const prop of ["overflow", "overflow-x", "overflow-inline"]) {
    for (const v of style.get(prop) ?? []) out.push(v.split(/\s+/)[0]);
  }
  return out;
}

const clips = (style) => inlineOverflow(style).some((v) => v === "hidden" || v === "clip");
const scrolls = (style) => inlineOverflow(style).some((v) => v === "auto" || v === "scroll");
const ellipsis = (style) => any(style, "text-overflow", (v) => v.includes("ellipsis"));
const lineClamp = (style) =>
  any(style, "-webkit-line-clamp", (v) => v !== "none") || any(style, "line-clamp", (v) => v !== "none");

/** A width the box cannot grow past, so its text wraps inside it. */
function widthCapped(style) {
  const capped = (v) => v !== "none" && v !== "auto" && !/content/.test(v);
  return ["max-width", "width", "max-inline-size", "inline-size"].some((p) => any(style, p, capped));
}

/** Visually hidden text (`clip: rect(…)`, a 1px box) is for screen readers; it has no row to leave. */
function visuallyHidden(style) {
  return (
    any(style, "clip", (v) => v.startsWith("rect")) ||
    any(style, "clip-path", (v) => v.startsWith("inset(50%")) ||
    any(style, "width", (v) => /^(?:0|1px)$/.test(v))
  );
}

/**
 * A row flex container: only inside one does `flex: none` fix a child's width.
 * In a column it fixes the height, and the width still stretches to the column.
 */
function rowFlex(style) {
  return (
    any(style, "display", (v) => /^(?:inline-)?flex$/.test(v)) &&
    !any(style, "flex-direction", (v) => v.startsWith("column")) &&
    !any(style, "flex-flow", (v) => v.startsWith("column"))
  );
}

/**
 * Why text in a box with this style can run out of its row, or null.
 * Rigid means it neither shrinks nor wraps; it is sound when it clips with an
 * ellipsis, scrolls, clamps, or (still wrapping) has a width cap. None of those
 * but the cap helps a box that cannot shrink: it is as wide as its text, so
 * there is nothing for the ellipsis or the scrollbar to cut. `flex: none`
 * counts only when the parent is known to be a row flex container: an unknown
 * parent (a component boundary) is not evidence, and the gate does not guess.
 */
function rigidReason(style, parentStyle) {
  if (visuallyHidden(style)) return null;
  const shrinkless = cannotShrink(style) && parentStyle !== null && rowFlex(parentStyle);
  const nowrap = noWrap(style);
  if (!shrinkless && !nowrap) return null;
  const bounded = (clips(style) && (ellipsis(style) || lineClamp(style))) || scrolls(style);
  const capped = widthCapped(style);
  if (capped && (bounded || !nowrap)) return null;
  if (bounded && (!shrinkless || mayShrink(style))) return null;
  if (bounded) return "cannot shrink (flex: none / flex-shrink: 0), so it is as wide as its text and its ellipsis or scroll never applies";
  if (shrinkless && nowrap) return "cannot shrink (flex: none / flex-shrink: 0) and does not wrap (nowrap)";
  if (shrinkless) return "cannot shrink (flex: none / flex-shrink: 0), so it sits at its full one-line width";
  return "does not wrap (nowrap) and nothing clips it";
}

/** Shorthands and the longhands they reset, for a rule that outranks another. */
const RESETS = { flex: ["flex-shrink"], overflow: ["overflow-x", "overflow-inline"] };

/** A rule's declarations laid over a style: replaced, or added when they apply only in some @media. */
function layOver(style, rule) {
  for (const [prop, values] of rule.style) {
    if (!rule.conditional) for (const key of [prop, ...(RESETS[prop] ?? [])]) style.delete(key);
    for (const value of values) addDecl(style, prop, value);
  }
}

function declsOf(rule) {
  const style = newStyle();
  rule.each((node) => {
    if (node.type === "decl") addDecl(style, node.prop, node.value);
  });
  return style;
}

/**
 * Every simple-class rule's declarations, per class, across the stylesheets given,
 * and (as `index.childRules`) the rules that reach a child by position or tag.
 */
function buildClassIndex(files, parseCss) {
  const index = new Map();
  index.childRules = [];
  const errors = [];
  for (const file of files) {
    const parsed = parseCss(file, fs.readFileSync(file, "utf8"));
    if (parsed.error) {
      errors.push(parsed.error);
      continue;
    }
    parsed.root.walkRules((rule) => {
      if (inKeyframes(rule)) return;
      const style = declsOf(rule);
      for (const selector of rule.selectors) {
        const child = childRule(selector);
        if (child) index.childRules.push({ ...child, style, conditional: rule.parent.type === "atrule" });
        const cls = classOf(selector);
        if (!cls) continue;
        if (!index.has(cls)) index.set(cls, newStyle());
        mergeInto(index.get(cls), style);
      }
    });
  }
  // Stable: rules of equal weight keep source order, so the later one wins.
  index.childRules.sort((a, b) => a.weight - b.weight);
  return { index, errors };
}

/** The merged style of an element carrying these classes. */
function styleOfClasses(index, classes) {
  const style = newStyle();
  for (const cls of classes) {
    const own = index.get(cls);
    if (own) mergeInto(style, own);
  }
  return style;
}

/**
 * Why this element (`{ classes, tag, parentClasses, positions }`) can run out of
 * its row at some position it can take, or null. Given `via` (a child rule), only
 * the positions that rule reaches are asked about.
 */
function elementReason(index, el, via = null) {
  const parent = el.parentClasses ? styleOfClasses(index, el.parentClasses) : null;
  const base = styleOfClasses(index, el.classes);
  if (!el.positions.length) return via ? null : rigidReason(base, parent);
  for (const at of el.positions) {
    if (via && !applies(via, el, at)) continue;
    const style = newStyle();
    mergeInto(style, base);
    for (const rule of index.childRules) if (applies(rule, el, at)) layOver(style, rule);
    const reason = rigidReason(style, parent);
    if (!reason) continue;
    const place = at.first && at.last ? "only" : at.last ? "last" : at.first ? "first" : "middle";
    return rigidReason(base, parent) ? reason : `as the ${place} child of '.${el.parentClasses.join(".")}' ${reason}`;
  }
  return null;
}

module.exports = {
  buildClassIndex,
  classOf,
  clips,
  declsOf,
  elementReason,
  ellipsis,
  inKeyframes,
  isSelectRule,
  lineClamp,
  noWrap,
  visuallyHidden,
  styleOfClasses,
};
