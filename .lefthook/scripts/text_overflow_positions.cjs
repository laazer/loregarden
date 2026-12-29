/**
 * Rules that style a child by where it sits (`.row > :last-child`, `.row > span`)
 * rather than by its own class, and where each JSX element can sit.
 *
 * Home's Running now card had `.home-run-line > :last-child { flex: none }` for
 * the time on the right. The line above the vine renders its second child only
 * for a quiet run, so on a busy one the activity text was first *and* last, took
 * the `flex: none`, and ran across the page. No class in either file was rigid:
 * the overflow exists only at that position.
 */

const COMPOUND = /^(\*|[a-z][\w-]*)?(?:\.([A-Za-z_][\w-]*))?((?::[a-z-]+(?:\(:[a-z-]+\))?)*)$/;

/** What each position pseudo-class asks of a child that is (or is not) first and last. */
const POSITION = {
  ":first-child": (at) => at.first,
  ":last-child": (at) => at.last,
  ":only-child": (at) => at.first && at.last,
  ":not(:first-child)": (at) => !at.first,
  ":not(:last-child)": (at) => !at.last,
  ":not(:only-child)": (at) => !(at.first && at.last),
};

/**
 * `{ parent, tag, cls, tests, weight }` for a selector ending in `.parent > child`
 * where the child is named by tag or position, or null. A selector with a part this
 * does not model (`:nth-child`, `:hover`, an attribute) is left out, not guessed at.
 */
function childRule(selector) {
  const match = /(?:^|[\s>+~])\.([A-Za-z_][\w-]*)\s*>\s*([^\s>+~]+)$/.exec(selector.trim());
  const child = match && COMPOUND.exec(match[2]);
  if (!child) return null;
  const [, tag, cls, pseudos] = child;
  const names = pseudos.match(/:not\([^)]*\)|:[a-z-]+/g) ?? [];
  // `.parent > .child` alone is an ordinary class rule; the class index has it.
  if ((cls && !names.length) || names.some((name) => !POSITION[name])) return null;
  const ancestors = (selector.slice(0, match.index).match(/[.:[]/g) ?? []).length;
  return {
    parent: match[1],
    tag: tag && tag !== "*" ? tag : null,
    cls: cls ?? null,
    tests: names.map((name) => POSITION[name]),
    weight: 1 + ancestors + (cls ? 1 : 0) + names.length,
  };
}

/** Whether a child rule applies to this element when it sits `at` { first, last }. */
function applies(rule, el, at) {
  return (
    el.parentClasses.includes(rule.parent) &&
    (!rule.tag || rule.tag === el.tag) &&
    (!rule.cls || el.classes.includes(rule.cls)) &&
    rule.tests.every((test) => test(at))
  );
}

/** Whether a JSX child can render no element: a guard, an empty list, or bare text. */
function canRenderNoElement(ts, node, isText) {
  if (ts.isJsxText(node)) return true;
  if (ts.isJsxExpression(node)) return !node.expression || canRenderNoElement(ts, node.expression, isText);
  if (ts.isParenthesizedExpression(node)) return canRenderNoElement(ts, node.expression, isText);
  if (ts.isConditionalExpression(node)) {
    return canRenderNoElement(ts, node.whenTrue, isText) || canRenderNoElement(ts, node.whenFalse, isText);
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) return true;
  if (node.kind === ts.SyntaxKind.NullKeyword || node.kind === ts.SyntaxKind.FalseKeyword) return true;
  if (ts.isIdentifier(node) && node.text === "undefined") return true;
  return ts.isStringLiteralLike(node) || isMap(ts, node) || isText(node);
}

function isMap(ts, node) {
  return (
    ts.isCallExpression(node) &&
    ts.isPropertyAccessExpression(node.expression) &&
    /^(?:map|flatMap)$/.test(node.expression.name.text)
  );
}

/**
 * Every `{ first, last }` an element can have among its parent element's children.
 * Empty when it is not (perhaps through a guard or a `.map`) a child of one: a
 * fragment or a prop puts it somewhere this file does not say.
 */
function positionsOf(ts, element, isText) {
  let child = element;
  let repeated = false;
  while (child.parent && !ts.isJsxElement(child.parent)) {
    child = child.parent;
    if (ts.isJsxFragment(child) || ts.isJsxAttribute(child)) return [];
    repeated = repeated || isMap(ts, child);
  }
  if (!child.parent) return [];
  const siblings = child.parent.children.filter((c) => !ts.isJsxText(c));
  const index = siblings.indexOf(child);
  const ends = (others) => [
    ...(others.every((c) => canRenderNoElement(ts, c, isText)) ? [true] : []),
    ...(others.length || repeated ? [false] : []),
  ];
  const lasts = ends(siblings.slice(index + 1));
  return ends(siblings.slice(0, index)).flatMap((first) => lasts.map((last) => ({ first, last })));
}

module.exports = { applies, childRule, positionsOf };
