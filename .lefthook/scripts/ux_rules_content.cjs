/**
 * UX gate, rules 4, 9, 10 and 11: what a page puts in front of its reader. An
 * empty list says so, a form opens in a dialog, a program's own text waits until
 * it is asked for, and every empty or failed read looks like the others.
 */

const fs = require("fs");
const path = require("path");

const { walk, walkElements, elementName, attributeValue, isIntrinsic } = require("./gate_jsx.cjs");
const { spanTouched } = require("./gate_waivers.cjs");

// Any of these appearing in a file is a handled empty case. Deliberately broad:
// the gate's job is to notice a list nobody thought about, not to dictate how
// the empty state is written.
const EMPTY_STATE_PATTERNS = [
  // `?.` is written as often as `.` here, and a check the gate cannot see is a
  // finding it invents: `if (!findings?.length) return null` is a handled empty
  // case that the un-optional form of this pattern read as an unhandled one.
  /\??\.length\s*===?\s*0/,
  /\??\.length\s*(?:\?|>|&&)/,
  /!\w[\w.?]*\??\.length/,
  /\blength\s*<\s*1\b/,
  /\bisEmpty\b/,
  /\bEmpty(?:State|List|Message|Placeholder)\b/,
  /\bemptyLabel\b/,
  /\bnoResults\b/i,
];

// A file with none of these is not rendering fetched data, so a .map() in it is
// over something the author wrote by hand and cannot surprise anyone by being
// empty.
const ASYNC_SOURCE_PATTERNS = [
  /\bawait\b/,
  /\bfetch\(/,
  /\buseQuery\b/,
  /\buseSWR\b/,
  /\buseEffect\b/,
  /\buse[A-Z]\w*Store\b/,
  /\brequest\(/,
];

/** Identifiers bound to an array literal in this file — handwritten, never surprising. */
function literalArrayNames(ast) {
  const names = new Set();
  walk(ast, (node) => {
    if (node.type !== "VariableDeclarator") return;
    if (!node.id || node.id.type !== "Identifier") return;
    if (node.init && node.init.type === "ArrayExpression") names.add(node.id.name);
  });
  return names;
}

/** The identifier a `.map()` is called on: `rows` in `rows.map`, `a.b` in `a.b.map`. */
function mappedBaseName(callee) {
  let object = callee.object;
  while (object && object.type === "MemberExpression") object = object.object;
  return object && object.type === "Identifier" ? object.name : "";
}

/** 4. A fetched list whose empty case nothing renders. */
function missingEmptyStateErrors({ filePath, ast, content, added, waivers }) {
  if (!ASYNC_SOURCE_PATTERNS.some((re) => re.test(content))) return [];
  if (EMPTY_STATE_PATTERNS.some((re) => re.test(content))) return [];

  const literals = literalArrayNames(ast);
  const found = [];
  const reported = new Set();
  walk(ast, (node) => {
    if (node.type !== "CallExpression") return;
    const callee = node.callee;
    if (!callee || callee.type !== "MemberExpression") return;
    if (!callee.property || callee.property.name !== "map") return;

    // Only a map that renders. A map producing values is not an empty state.
    const body = node.arguments[0];
    if (!body || (body.type !== "ArrowFunctionExpression" && body.type !== "FunctionExpression")) {
      return;
    }
    let rendersJsx = false;
    let rendersOptions = false;
    walk(body, (inner) => {
      if (inner.type === "JSXElement" || inner.type === "JSXFragment") rendersJsx = true;
      if (inner.type === "JSXOpeningElement" && elementName(inner) === "option") {
        rendersOptions = true;
      }
    });
    if (!rendersJsx) return;
    // A `<select>` with no options is a disabled picker, not a blank pane. The
    // control still renders and still says what it is.
    if (rendersOptions) return;

    const base = mappedBaseName(callee);
    // A literal array in this file, or an imported SCREAMING_SNAKE constant:
    // both are lists the author wrote out, and neither can arrive empty.
    if (base && (literals.has(base) || /^[A-Z0-9_]+$/.test(base))) return;

    const start = node.loc.start.line;
    const end = node.loc.end.line;
    if (!spanTouched(added, start, end)) return;
    if (waivers.waived(start, end)) return;
    if (reported.has(start)) return;
    reported.add(start);

    found.push(
      `${filePath}:${start}: ${base || "this list"}.map() renders rows, but nothing in this ` +
        `file handles the empty case — zero rows and a failed load look identical to the ` +
        `user; render an empty state, or waive with 'ux-ok:' if a parent renders it`,
    );
  });
  return found;
}

const DIALOG_PATTERNS = [/\bModalShell\b/, /role=["']dialog["']/, /<dialog\b/];
const FORM_FIELD_NAMES = new Set(["input", "select", "textarea", "Input", "Select", "Textarea"]);
const NOT_A_FIELD_TYPES = new Set(["hidden", "submit", "button", "reset", "image"]);

function formFieldCount(formElement) {
  let fields = 0;
  walk(formElement, (node) => {
    if (node.type !== "JSXOpeningElement" || !FORM_FIELD_NAMES.has(elementName(node))) return;
    if (!NOT_A_FIELD_TYPES.has(attributeValue(node, "type"))) fields += 1;
  });
  return fields;
}

/** 9. A multi-field form or a file picker on the page instead of in a modal. */
function inlineFormErrors({ filePath, ast, content, added, waivers }) {
  if (DIALOG_PATTERNS.some((re) => re.test(content))) return [];
  const importFile = /import/i.test(path.basename(filePath));
  const found = [];
  walk(ast, (node) => {
    if (node.type !== "JSXElement") return;
    const opening = node.openingElement;
    const name = elementName(opening);
    let what = "";
    if (name === "form") {
      if (attributeValue(opening, "role") === "search") return;
      const fields = formFieldCount(node);
      if (fields < 2) return;
      what = `a form with ${fields} fields`;
    } else if (
      importFile &&
      FORM_FIELD_NAMES.has(name) &&
      attributeValue(opening, "type") === "file"
    ) {
      what = "a file picker (an import flow)";
    } else {
      return;
    }
    const start = opening.loc.start.line;
    const end = opening.loc.end.line;
    if (!spanTouched(added, start, end)) return;
    if (waivers.waived(start, end)) return;
    found.push(
      `${filePath}:${start}: ${what} is laid out on the page, and nothing in this file ` +
        `opens a dialog — forms and import flows open in a modal; render it in a ModalShell ` +
        `from this file (or waive with 'ux-ok:' and why it must stay inline)`,
    );
  });
  return found;
}

// Fields that hold what a program wrote, at whatever length it wrote it.
const MACHINE_TEXT_FIELDS = new Set([
  "error_message",
  "failure_reason",
  "last_probe_error",
  "log_tail",
  "stderr",
  "stdout",
  "traceback",
]);

// `detail` names a sentence we wrote as often as a program's own account, so it
// counts only in a file that reads it from an API where it is the latter.
const MACHINE_DETAIL_SOURCES = new Set(["mergeQueueApi"]);

/** The fields that hold machine text in this file. */
function machineTextFields(ast) {
  const readsMachineDetail = ast.body.some(
    (node) =>
      node.type === "ImportDeclaration" &&
      MACHINE_DETAIL_SOURCES.has(String(node.source.value).split("/").pop()),
  );
  return readsMachineDetail ? new Set([...MACHINE_TEXT_FIELDS, "detail"]) : MACHINE_TEXT_FIELDS;
}

// Where a reader has asked for it: a fold, or a dialog.
const ON_REQUEST_ELEMENTS = new Set(["details", "ModalShell", "WhyDialog"]);

/**
 * The machine-text field an expression puts on screen, or null.
 *
 * Follows only what is rendered: a condition's test and a function's arguments
 * are read, not shown, and `describeError(row.detail)` is wording it. A method
 * or index on the field (`detail.split("\n")[0]`) still shows it.
 */
function renderedMachineText(node, fields) {
  const shown = (part) => renderedMachineText(part, fields);
  if (!node) return null;
  switch (node.type) {
    case "ChainExpression":
    case "TSNonNullExpression":
    case "TSAsExpression":
      return shown(node.expression);
    case "MemberExpression":
      if (!node.computed && fields.has(node.property.name)) return node.property.name;
      return node.computed ? shown(node.object) : null;
    case "CallExpression":
      return node.callee.type === "MemberExpression" ? shown(node.callee.object) : null;
    case "ConditionalExpression":
      return shown(node.consequent) || shown(node.alternate);
    case "LogicalExpression":
      return (
        shown(node.right) ||
        (node.operator === "&&" ? null : shown(node.left))
      );
    case "BinaryExpression":
      return node.operator === "+"
        ? shown(node.left) || shown(node.right)
        : null;
    case "TemplateLiteral":
      return node.expressions.map(shown).find(Boolean) || null;
    default:
      return null;
  }
}

/** 10. A log or a recorded reason laid straight onto the page. */
function machineTextErrors({ filePath, ast, added, waivers }) {
  const fields = machineTextFields(ast);
  const found = [];
  walkElements(ast, (element, ancestors) => {
    if ([element, ...ancestors].some((el) => ON_REQUEST_ELEMENTS.has(elementName(el.openingElement)))) return;
    for (const child of childExpressions(element)) {
      const field = renderedMachineText(child.expression, fields);
      if (!field) continue;
      const start = child.loc.start.line;
      const end = child.loc.end.line;
      if (!spanTouched(added, start, end)) continue;
      if (waivers.waived(start, end)) continue;
      found.push(
        `${filePath}:${start}: \`${field}\` is printed on the page — it is text a program wrote, ` +
          `at any length, and it buries the state and the action; say what happened in a short ` +
          `headline and put the full text behind a WhyDialog or a <details>`,
      );
    }
  });
  return found;
}

/** An element's own `{…}` children, looking through fragments. */
function childExpressions(node) {
  return (node.children || []).flatMap((child) => {
    if (child.type === "JSXExpressionContainer") return [child];
    return child.type === "JSXFragment" ? childExpressions(child) : [];
  });
}

const SHARED_STATES = path.join("components", "garden", "GardenState.tsx");

/**
 * Whether the app this file belongs to has the shared states to use instead. The
 * gate also runs in workspaces that do not, where the rule would have no remedy.
 */
function hasSharedStates(filePath) {
  let dir = path.dirname(path.resolve(filePath));
  while (dir !== path.dirname(dir)) {
    if (fs.existsSync(path.join(dir, SHARED_STATES))) return true;
    dir = path.dirname(dir);
  }
  return false;
}

// Narrow on purpose: each names a whole state. "No milestone" in a cell is a
// value, "Could not save" is an action's outcome, and "no run history yet" in lower
// case is a caption under a figure; none of them is one.
const ONE_OFF_STATES = [
  { shape: /^(?:Could not|Couldn.?t|Failed to|Unable to) (?:load|read|fetch)\b/, use: "LoadFailed" },
  { shape: /^(?:No|Nothing|None)\b.*\bmatch(?:es)?\b/, use: "NoMatches" },
  { shape: /^(?:No|Nothing|None)\b.*\byet\b/, use: "NothingYet" },
];

/** Every wording an expression can put on screen; a value inside one reads as "…". */
function wordings(node) {
  if (!node) return [];
  switch (node.type) {
    case "Literal":
      return typeof node.value === "string" ? [node.value] : [];
    case "TemplateLiteral":
      return [node.quasis.map((part) => part.value.cooked).join("…")];
    case "ConditionalExpression":
      return [...wordings(node.consequent), ...wordings(node.alternate)];
    case "LogicalExpression":
      return [...wordings(node.left), ...wordings(node.right)];
    default:
      return [];
  }
}

/** What an element says itself: its run of text, then each wording an expression may add. */
function elementWordings(element) {
  const run = element.children
    .map((child) => (child.type === "JSXText" ? child.value : "…"))
    .join("")
    .replace(/\s+/g, " ")
    .trim();
  const chosen = childExpressions(element).flatMap((child) => wordings(child.expression));
  return [run, ...chosen];
}

/** 11. An empty or failed read worded in bare markup instead of the shared states. */
function oneOffStateErrors({ filePath, ast, added, waivers }) {
  if (path.basename(filePath) === path.basename(SHARED_STATES) || !hasSharedStates(filePath)) return [];
  const found = [];
  walkElements(ast, (element) => {
    const name = elementName(element.openingElement);
    if (!isIntrinsic(name) || name === "option") return;
    const said = elementWordings(element);
    const state = ONE_OFF_STATES.find(({ shape }) => said.some((text) => shape.test(text)));
    if (!state) return;
    const start = element.loc.start.line;
    const end = element.loc.end.line;
    if (!spanTouched(added, start, end) || waivers.waived(start, end)) return;
    found.push(
      `${filePath}:${start}: this <${name}> words an empty or failed read by hand — render ` +
        `<${state.use}> from components/garden/GardenState (\`line\` for a panel, a picker or a ` +
        `dialog), so it looks like the others and keeps its way out; or waive with 'ux-ok:' and ` +
        `why this is a value beside other content rather than the state of the whole surface`,
    );
  });
  return found;
}

module.exports = {
  missingEmptyStateErrors,
  inlineFormErrors,
  machineTextErrors,
  oneOffStateErrors,
};
