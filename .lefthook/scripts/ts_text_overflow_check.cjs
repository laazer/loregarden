#!/usr/bin/env node
/**
 * Text that can run out of its row, caught before it is committed.
 *
 * The Past decisions list shipped rows whose ticket id and stage were
 * `flex: none`: on a narrow pane they kept their full width, crushed the title
 * to "Merge con…", and ran off the edge clipped mid-word ("lg-carry-product-3298 De").
 * Layout is a runtime fact, but every one of those rows was decidable from the
 * source: a box that cannot shrink and cannot wrap, holding data.
 *
 * Checks (diff-scoped, on .css and .tsx under the detected TypeScript root):
 *   1. Rigid data: a JSX element renders a value (`{ticket.title}`, a template,
 *      a call) inside a class that cannot shrink (`flex: none`,
 *      `flex-shrink: 0`) or cannot wrap (`white-space: nowrap`), and nothing
 *      bounds it (overflow hidden + text-overflow: ellipsis, a scroll, a line
 *      clamp, or a width cap on text that still wraps). Reported on the JSX
 *      line, and on a CSS line that makes a class rigid where TSX renders data
 *      in it. A box can be rigid only where it sits (`.row > :last-child`), so
 *      each element is judged at every position its optional siblings allow.
 *   2. Dead ellipsis: `text-overflow: ellipsis` on a class with no
 *      `overflow: hidden|clip`, so the ellipsis never draws. (A missing
 *      `white-space: nowrap` is not reported: it inherits, so an ancestor may set it.)
 *   3. Silent clip: a class that is nowrap and overflow hidden|clip with no
 *      ellipsis, which cuts text mid-word with no sign anything is missing.
 *
 * A case that is genuinely right says so on the line or in the comment above:
 *
 *     {/* overflow-ok: one of four fixed outcome labels, the longest 13 chars *\/}
 */

const fs = require("fs");
const path = require("path");

const { requireClientModule, EX_UNAVAILABLE } = require("./gate_client_modules.cjs");
const { isTestFile, parseArgv, resolveGateScope, runGate } = require("./ts_gate_scope.cjs");
const { waiversFor, spanTouched, shortWaiverErrors } = require("./gate_waivers.cjs");
const styles = require("./text_overflow_styles.cjs");
const { childRule, positionsOf } = require("./text_overflow_positions.cjs");

const ALLOW_MARKER = "overflow-ok:";
const SOURCE = /\.(css|tsx)$/;
const CSS = /\.css$/;
const TSX = /\.tsx$/;
// Names that hold elements, not text: what they render is decided elsewhere.
const NODE_NAME = /^(?:children|.*(?:icon|Icon|Element|Node|Content|Slot))$/;
// Names that hold numbers or enum members, and formatters that return a short fixed shape (a
// size, an age, a timestamp): their length is bounded by what they are.
const BOUNDED_NAME = /(?:^n|count|Count|total|Total|size|Size|bytes|Bytes|pct|Pct|percent|Percent|rank|Rank|index|Index|idx|age|Age|length|Ms|ms|seconds|Seconds|num|Num|state|State|status|Status|kind|Kind|tone|Tone|variant|Variant|level|Level|severity|Severity)$/;
// `STATE_LABELS[x]`: a lookup in a constant table is one of that table's fixed strings.
const CONSTANT_TABLE = /^[A-Z][A-Z0-9_]*$/;
const BOUNDED_CALL = /^(?:format|fmt|duration$|toLocale|toFixed|toPrecision|plural|humanize)/;

const errors = [];

function parseCss(filePath, content) {
  try {
    return { root: requireClientModule("postcss").parse(content, { from: filePath }) };
  } catch (err) {
    // Not a silent skip: a stylesheet this gate cannot read is one it did not check.
    return {
      error: `${filePath}: could not parse this stylesheet, so its text overflow was not checked: ${err.reason ?? err.message}`,
    };
  }
}

// --------------------------------------------------------------------------- //
// TSX: which elements render data, under which classes.

/** Static class names in a className expression; pieces next to `${…}` are dropped. */
function classNamesIn(ts, expr) {
  const pieces = [];
  const visit = (node) => {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      pieces.push(node.text);
    } else if (ts.isTemplateExpression(node)) {
      let text = node.head.text;
      for (const span of node.templateSpans) text += `\u0000${span.literal.text}`;
      pieces.push(text);
    } else {
      ts.forEachChild(node, visit);
    }
  };
  visit(expr);
  return pieces
    .flatMap((p) => p.split(/\s+/))
    .filter((t) => t && !t.includes("\u0000") && /^[A-Za-z_][\w-]*$/.test(t));
}

function calleeName(ts, call) {
  const callee = call.expression;
  if (ts.isIdentifier(callee)) return callee.text;
  if (ts.isPropertyAccessExpression(callee)) return callee.name.text;
  return "";
}

/** Whether an expression child renders text whose length the code does not fix. */
function rendersData(ts, expr) {
  if (!expr) return false;
  if (ts.isParenthesizedExpression(expr)) return rendersData(ts, expr.expression);
  if (ts.isTemplateExpression(expr)) return true;
  if (ts.isIdentifier(expr)) {
    return !NODE_NAME.test(expr.text) && !BOUNDED_NAME.test(expr.text) && expr.text !== "undefined";
  }
  if (ts.isPropertyAccessExpression(expr)) {
    return !NODE_NAME.test(expr.name.text) && !BOUNDED_NAME.test(expr.name.text);
  }
  if (ts.isElementAccessExpression(expr)) {
    return !(ts.isIdentifier(expr.expression) && CONSTANT_TABLE.test(expr.expression.text));
  }
  if (ts.isCallExpression(expr)) {
    const name = calleeName(ts, expr);
    return !/^(?:map|filter|flatMap|render.*|[A-Z].*)$/.test(name) && !BOUNDED_CALL.test(name);
  }
  if (ts.isConditionalExpression(expr)) {
    return rendersData(ts, expr.whenTrue) || rendersData(ts, expr.whenFalse);
  }
  if (ts.isBinaryExpression(expr)) {
    const op = expr.operatorToken.kind;
    if (op === ts.SyntaxKind.AmpersandAmpersandToken) return rendersData(ts, expr.right);
    if (op === ts.SyntaxKind.PlusToken) return true;
    if (op === ts.SyntaxKind.BarBarToken || op === ts.SyntaxKind.QuestionQuestionToken) {
      return rendersData(ts, expr.left) || rendersData(ts, expr.right);
    }
  }
  return false;
}

/** Static classes on a JSX element's className, or [] when it has none we can read. */
function elementClasses(ts, source, opening) {
  const attr = opening.attributes.properties.find(
    (p) => ts.isJsxAttribute(p) && p.name.getText(source) === "className" && p.initializer,
  );
  if (!attr) return [];
  const init = attr.initializer;
  const expr = ts.isJsxExpression(init) ? init.expression : init;
  return expr ? classNamesIn(ts, expr) : [];
}

/**
 * Elements that render data and have static classes, or a parent that has:
 * `{ file, line, endLine, tag, classes, parentClasses, positions }`. parentClasses is the
 * enclosing JSX element's classes, or null when it has none (or there is no
 * enclosing element in this file): its layout is then unknown.
 */
function dataElements(ts, file, content) {
  const source = ts.createSourceFile(file, content, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const lineOf = (pos) => source.getLineAndCharacterOfPosition(pos).line + 1;
  const found = [];
  const visit = (node, parentClasses) => {
    let here = parentClasses;
    if (ts.isJsxElement(node)) {
      const classes = elementClasses(ts, source, node.openingElement);
      const dataChild = node.children.filter(
        (c) => ts.isJsxExpression(c) && rendersData(ts, c.expression),
      );
      if ((classes.length || parentClasses) && dataChild.length) {
        found.push({
          file,
          line: lineOf(node.openingElement.getStart(source)),
          endLine: lineOf(dataChild[dataChild.length - 1].getEnd()),
          tag: node.openingElement.tagName.getText(source),
          classes,
          parentClasses,
          positions: parentClasses ? positionsOf(ts, node, (expr) => rendersData(ts, expr)) : [],
        });
      }
      here = classes.length ? classes : null;
    } else if (ts.isJsxSelfClosingElement(node) || ts.isJsxFragment(node)) {
      here = null;
    }
    ts.forEachChild(node, (child) => visit(child, here));
  };
  visit(source, null);
  return found;
}

// --------------------------------------------------------------------------- //

function flagger(found, filePath, added, waivers) {
  return (start, end, message) => {
    if (!spanTouched(added, start, end) || waivers.waived(start, end)) return;
    found.push(`${filePath}:${start}: ${message}`);
  };
}

function tsxErrors(ts, filePath, content, flag, classIndex) {
  for (const el of dataElements(ts, filePath, content)) {
    const reason = styles.elementReason(classIndex, el);
    if (!reason) continue;
    flag(
      el.line,
      el.endLine,
      `renders data in ${el.classes.length ? `'.${el.classes.join(".")}'` : `<${el.tag}>`}, which ${reason}; a long value runs out of its row. ` +
        "Let it shrink (flex: 0 1 auto, min-width: 0) with overflow: hidden + text-overflow: ellipsis + white-space: nowrap (and a title), let it wrap, or cap its width",
    );
  }
}

/** The style a rule's own class has across every stylesheet, else the rule's own declarations. */
function styleForRule(rule, classIndex) {
  const classes = rule.selectors.map(styles.classOf).filter(Boolean);
  if (classes.length) return { style: styles.styleOfClasses(classIndex, classes), classes };
  return { style: styles.declsOf(rule), classes: [] };
}

/** The first element a rule leaves rigid, as `{ name, reason, use }`, or null. */
function rigidUse(rule, classes, classIndex, usages) {
  const asked = [
    ...classes.map((cls) => ({ name: `.${cls}`, key: cls, via: null })),
    ...rule.selectors.flatMap((selector) => {
      const via = childRule(selector);
      return via ? [{ name: selector, key: `${via.parent} >`, via }] : [];
    }),
  ];
  for (const { name, key, via } of asked) {
    for (const use of usages().get(key) ?? []) {
      const reason = styles.elementReason(classIndex, use, via);
      if (reason) return { name, reason, use };
    }
  }
  return null;
}

const RIGID_DECL = /^(?:flex|flex-shrink|white-space|text-wrap|text-wrap-mode)$/;

function cssErrors(filePath, content, flag, classIndex, usages) {
  const parsed = parseCss(filePath, content);
  if (parsed.error) return [parsed.error];
  parsed.root.walkRules((rule) => {
    if (styles.inKeyframes(rule)) return;
    const { style, classes } = styleForRule(rule, classIndex);
    rule.each((decl) => {
      if (decl.type !== "decl") return;
      const start = decl.source.start.line;
      const end = decl.source.end ? decl.source.end.line : start;
      const prop = decl.prop.toLowerCase();
      const value = decl.value.toLowerCase();

      if (prop === "text-overflow" && value.includes("ellipsis")) {
        // Only the overflow half: `overflow` does not inherit, so its absence is
        // certain; `white-space: nowrap` does, and may come from an ancestor. A
        // <select> clips its own value, so it needs no overflow.
        if (!styles.clips(style) && !styles.isSelectRule(rule)) {
          flag(start, end, "text-overflow: ellipsis never draws without overflow: hidden (or clip) on the same box");
        }
      }

      if ((/^overflow(?:-x)?$/.test(prop) || RIGID_DECL.test(prop)) && styles.noWrap(style) && !styles.visuallyHidden(style) &&
          styles.clips(style) && !styles.ellipsis(style) && !styles.lineClamp(style)) {
        flag(start, end, "nowrap text with overflow hidden and no text-overflow: ellipsis is cut mid-word with no sign anything is missing; add the ellipsis (and a title)");
        return;
      }

      if (RIGID_DECL.test(prop)) {
        const rigid = rigidUse(rule, classes, classIndex, usages);
        if (rigid) {
          flag(
            start,
            end,
            `'${rigid.name}' ${rigid.reason}, and ${rigid.use.file}:${rigid.use.line} renders data in it; ` +
              "a long value runs out of its row. Let it shrink with overflow: hidden + text-overflow: ellipsis, let it wrap, or cap its width",
          );
        }
      }
    });
  });
  return [];
}

// --------------------------------------------------------------------------- //

const invocation = parseArgv(process.argv.slice(2), SOURCE);
const { label } = invocation;

async function run() {
  // `sourceFiles` is the whole tree under the detected root, not scoped to the
  // diff: the class index and the usage index both need every stylesheet and
  // every component, since a change on line N of a shared class can only be
  // judged against every place that class renders data.
  const { files: args, touched, repoRoot, sourceFiles } = await resolveGateScope(invocation);
  if (args.length === 0) {
    return 0;
  }

  const built = styles.buildClassIndex(sourceFiles.filter((f) => CSS.test(f)), parseCss);
  errors.push(...built.errors);
  const classIndex = built.index;

  let ts = null;
  function typescript() {
    // Not `??=`: Node <15 cannot parse it, and the gate must load there far enough to report itself unavailable.
    if (ts === null) ts = requireClientModule("typescript");
    return ts;
  }

  /** class (or `parent >`) → elements rendering data in it (or in its children), across the whole tree; built on first need. */
  let usageIndex = null;
  function usages() {
    if (usageIndex) return usageIndex;
    usageIndex = new Map();
    for (const file of sourceFiles.filter((f) => TSX.test(f))) {
      if (isTestFile(file)) continue;
      const rel = path.relative(repoRoot, file);
      for (const el of dataElements(typescript(), rel, fs.readFileSync(file, "utf8"))) {
        for (const cls of [...el.classes, ...(el.parentClasses ?? []).map((p) => `${p} >`)]) {
          if (!usageIndex.has(cls)) usageIndex.set(cls, []);
          usageIndex.get(cls).push(el);
        }
      }
    }
    return usageIndex;
  }

  for (const filePath of args) {
    if (isTestFile(filePath)) continue;
    const content = fs.readFileSync(filePath, "utf8");
    const lines = content.split("\n");
    const waivers = waiversFor(ALLOW_MARKER, lines);
    // The touched-line set comes from the scope that was RESOLVED, never from a
    // fresh diff of this file against HEAD: on a clean tree that yields an empty
    // added set, filters every finding out, and reproduces the silent-pass bug
    // this gate's sibling checks fixed (lg-carry-product-3279). `--all` answers
    // `null`, which `spanTouched` reads as "every line counts".
    const { added } = touched(filePath, lines.length);

    const found = [];
    const flag = flagger(found, filePath, added, waivers);
    if (TSX.test(filePath)) tsxErrors(typescript(), filePath, content, flag, classIndex);
    else errors.push(...cssErrors(filePath, content, flag, classIndex, usages));
    errors.push(...found);
    errors.push(
      ...shortWaiverErrors(ALLOW_MARKER, filePath, lines, added, waivers, "say why this text always fits"),
    );
  }

  if (errors.length > 0) {
    console.error(`${label}: text overflow check failed:`);
    for (const err of errors) {
      console.error(` - ${err}`);
    }
    return 1;
  }

  console.log(`${label}: text overflow checks passed.`);
  return 0;
}

runGate(label, run, EX_UNAVAILABLE);
