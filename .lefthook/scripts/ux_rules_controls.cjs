/**
 * UX gate, rules 1-3: a control has a name, a keyboard reaches it, and what a
 * click dismisses, Escape dismisses too.
 */

const {
  walk,
  elementName,
  isIntrinsic,
  attributeValue,
  attributeNames,
} = require("./gate_jsx.cjs");
const { spanTouched } = require("./gate_waivers.cjs");

// Elements the browser already makes focusable, clickable and announceable.
// `label` and `option` are here because a click on them is handled by the
// control they belong to, not by them.
const NATIVELY_INTERACTIVE = new Set([
  "a",
  "button",
  "input",
  "label",
  "option",
  "select",
  "summary",
  "textarea",
]);

// Controls that owe an accessible name. `Button` is the themed primitive in
// components/ui: it renders a <button> with its children as-is, so the same
// obligation applies — and without it here, the theme gate's push off raw
// <button> would quietly take every button out of this check.
const NAMED_CONTROLS = new Set(["a", "button", "Button"]);

// Attributes that give an element an accessible name.
const NAMING_ATTRS = new Set(["aria-label", "aria-labelledby", "title"]);

// An element hidden from the accessibility tree on purpose. A modal backdrop is
// the case here: it is `role="presentation"` precisely so it is not announced or
// tabbed to, so demanding tabIndex on it would be asking for the opposite of
// what it is for. Its keyboard obligation is Escape, checked separately.
const PRESENTATIONAL_ROLES = new Set(["presentation", "none"]);

// Structure, not a control. A `role="dialog"` panel carrying
// `onClick={(e) => e.stopPropagation()}` is stopping the backdrop from closing
// underneath it, and asking that container for a key handler is asking it to be
// something it is not. The widget roles — button, link, tab, menuitem — are
// deliberately absent: those genuinely owe the keyboard an answer.
const CONTAINER_ROLES = new Set([
  "alertdialog",
  "dialog",
  "document",
  "group",
  "list",
  "listitem",
  "region",
  "toolbar",
]);

// Handling a key press by name. Any of these means the file thought about the
// keyboard path out; which key object it reads from is not this gate's business.
const ESCAPE_PATTERNS = [/["'`]Escape["'`]/, /\bkeyCode\s*===?\s*27\b/, /\buseDialogDismiss\b/];

/**
 * Whether the element carries its own visible or announced text.
 *
 * A `{expr}` child returns null, not false: the expression may well be a label,
 * and a gate that cannot tell must not accuse.
 */
function hasOwnText(element) {
  let sawExpression = false;
  let sawText = false;
  for (const child of element.children || []) {
    if (child.type === "JSXText" && child.value.trim() !== "") sawText = true;
    else if (child.type === "JSXExpressionContainer") sawExpression = true;
    else if (child.type === "JSXElement" || child.type === "JSXFragment") {
      const nested = hasOwnText(child);
      if (nested === null) sawExpression = true;
      else if (nested) sawText = true;
    }
  }
  if (sawText) return true;
  return sawExpression ? null : false;
}

/** 1. A control with no name at all — not spoken, not hoverable, not guessable. */
function unnamedControlErrors({ filePath, ast, added, waivers }) {
  const found = [];
  walk(ast, (node) => {
    if (node.type !== "JSXElement") return;
    const name = elementName(node.openingElement);
    if (!NAMED_CONTROLS.has(name)) return;

    const start = node.loc.start.line;
    const end = node.loc.end.line;
    if (!spanTouched(added, start, end)) return;
    if (waivers.waived(start, end)) return;

    const { names, hasSpread } = attributeNames(node.openingElement);
    // Props may arrive wholesale, and dangerouslySetInnerHTML has children we
    // cannot read. Either way the name may be there; do not guess.
    if (hasSpread || names.has("dangerouslySetInnerHTML")) return;
    if ([...NAMING_ATTRS].some((attr) => names.has(attr))) return;

    const text = hasOwnText(node);
    if (text === true || text === null) return;

    found.push(
      `${filePath}:${start}: <${name}> has no text and no aria-label/title — a screen ` +
        `reader announces it as "button", and a hover explains nothing; add an aria-label ` +
        `naming the action`,
    );
  });
  return found;
}

/** 2. Clickable to a mouse, invisible to a keyboard. */
function keyboardUnreachableErrors({ filePath, ast, added, waivers }) {
  const found = [];
  walk(ast, (node) => {
    if (node.type !== "JSXOpeningElement") return;
    const name = elementName(node);
    if (!isIntrinsic(name) || NATIVELY_INTERACTIVE.has(name)) return;

    const { names, hasSpread } = attributeNames(node);
    if (!names.has("onClick") || hasSpread) return;

    const start = node.loc.start.line;
    const end = node.loc.end.line;
    if (!spanTouched(added, start, end)) return;
    if (waivers.waived(start, end)) return;

    const role = attributeValue(node, "role");
    // A backdrop is presentational by design; its obligation is Escape, below.
    if (PRESENTATIONAL_ROLES.has(role) || CONTAINER_ROLES.has(role)) return;

    const missing = [];
    if (!names.has("role")) missing.push("role");
    if (!names.has("tabIndex")) missing.push("tabIndex");
    if (!["onKeyDown", "onKeyUp", "onKeyPress"].some((k) => names.has(k))) {
      missing.push("a key handler");
    }
    if (missing.length === 0) return;

    found.push(
      `${filePath}:${start}: <${name} onClick> is missing ${missing.join(", ")} — a keyboard ` +
        `user cannot reach or fire it; use <button> for an action, or add role, tabIndex ` +
        `and onKeyDown`,
    );
  });
  return found;
}

/**
 * 3. Dismissable by mouse, not by keyboard.
 *
 * A backdrop wired to `onClick={onClose}` is the app saying this thing is
 * dismissable. Without an Escape handler that promise holds for a pointer and
 * breaks for everything else — and once a focus trap is in place, a keyboard
 * operator is not merely inconvenienced, they are held inside a dialog with no
 * way out that does not involve a mouse.
 */
function backdropWithoutEscapeErrors({ filePath, ast, content, added, waivers }) {
  if (ESCAPE_PATTERNS.some((re) => re.test(content))) return [];

  const found = [];
  walk(ast, (node) => {
    if (node.type !== "JSXOpeningElement") return;
    if (!PRESENTATIONAL_ROLES.has(attributeValue(node, "role"))) return;
    const { names } = attributeNames(node);
    if (!names.has("onClick")) return;

    const start = node.loc.start.line;
    const end = node.loc.end.line;
    if (!spanTouched(added, start, end)) return;
    if (waivers.waived(start, end)) return;

    found.push(
      `${filePath}:${start}: this backdrop closes on click, but nothing in this file ` +
        `handles Escape — a keyboard operator inside the focus trap has no way out; ` +
        `close on Escape as well`,
    );
  });
  return found;
}

module.exports = {
  NAMING_ATTRS,
  unnamedControlErrors,
  keyboardUnreachableErrors,
  backdropWithoutEscapeErrors,
};
