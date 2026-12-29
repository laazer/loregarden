/**
 * AST helpers shared by the frontend gates that read TS/TSX: the theme and type
 * gates (style objects) and the UX gate's rule modules (elements and attributes).
 */

const { parse } = require("./gate_client_modules.cjs");

function parseFile(content) {
  try {
    return parse(content, { jsx: true, loc: true, range: false, comment: false });
  } catch {
    // silent-ok: tsc and oxlint both report syntax errors, and far better
    return null;
  }
}

function walk(node, visit) {
  if (!node || typeof node.type !== "string") return;
  visit(node);
  for (const key of Object.keys(node)) {
    if (key === "parent" || key === "loc") continue;
    const value = node[key];
    if (Array.isArray(value)) {
      for (const child of value) walk(child, visit);
    } else if (value && typeof value.type === "string") {
      walk(value, visit);
    }
  }
}

function attributeName(attr) {
  return attr.type === "JSXAttribute" && attr.name && attr.name.type === "JSXIdentifier"
    ? attr.name.name
    : "";
}

/** The literal text of a string or template literal; null for anything computed. */
function literalText(node) {
  if (!node) return null;
  if (node.type === "Literal" && typeof node.value === "string") return node.value;
  if (node.type === "TemplateLiteral") return node.quasis.map((q) => q.value.cooked).join(" ");
  if (node.type === "JSXExpressionContainer") return literalText(node.expression);
  return null;
}

function propertyKey(prop) {
  if (prop.key.type === "Identifier") return prop.key.name;
  if (prop.key.type === "Literal") return String(prop.key.value);
  return "";
}

/** The tag as written: "div", "Dialog.Panel", or "" for something dynamic. */
function elementName(opening) {
  const name = opening && opening.name;
  if (!name) return "";
  if (name.type === "JSXIdentifier") return name.name;
  if (name.type === "JSXMemberExpression") {
    return `${elementNameOf(name.object)}.${name.property.name}`;
  }
  return "";
}

function elementNameOf(node) {
  if (!node) return "";
  if (node.type === "JSXIdentifier") return node.name;
  if (node.type === "JSXMemberExpression") {
    return `${elementNameOf(node.object)}.${node.property.name}`;
  }
  return "";
}

/** An intrinsic element is lowercase; a component is not, and we cannot see inside it. */
function isIntrinsic(name) {
  return name !== "" && name[0] === name[0].toLowerCase() && !name.includes(".");
}

/** The literal string value of one attribute, or "" when it is not a literal. */
function attributeValue(opening, wanted) {
  for (const attr of opening.attributes || []) {
    if (attr.type === "JSXSpreadAttribute") continue;
    if (!attr.name || attr.name.name !== wanted) continue;
    const value = attr.value;
    if (value && value.type === "Literal" && typeof value.value === "string") return value.value;
    return "";
  }
  return "";
}

function attributeNames(opening) {
  const names = new Set();
  let hasSpread = false;
  for (const attr of opening.attributes || []) {
    if (attr.type === "JSXSpreadAttribute") {
      hasSpread = true;
      continue;
    }
    const name = attr.name;
    if (!name) continue;
    if (name.type === "JSXIdentifier") names.add(name.name);
    else if (name.type === "JSXNamespacedName") {
      names.add(`${name.namespace.name}:${name.name.name}`);
    }
  }
  return { names, hasSpread };
}

/** Like `walk`, but visits JSX elements only, handing each the elements that enclose it. */
function walkElements(node, visit, ancestors = []) {
  if (!node || typeof node.type !== "string") return;
  const isElement = node.type === "JSXElement";
  if (isElement) visit(node, ancestors);
  const next = isElement ? [...ancestors, node] : ancestors;
  for (const key of Object.keys(node)) {
    if (key === "parent" || key === "loc") continue;
    const value = node[key];
    if (Array.isArray(value)) {
      for (const child of value) walkElements(child, visit, next);
    } else if (value && typeof value.type === "string") {
      walkElements(value, visit, next);
    }
  }
}

/** The attribute node itself, or null — for when presence and value both matter. */
function attributeNode(opening, wanted) {
  for (const attr of opening.attributes || []) {
    if (attr.type === "JSXSpreadAttribute") continue;
    if (attr.name && attr.name.name === wanted) return attr;
  }
  return null;
}

/** `false` only for an attribute written as literally false; present-and-unknown is true. */
function attributeIsOn(opening, wanted) {
  const attr = attributeNode(opening, wanted);
  if (!attr) return false;
  const value = attr.value;
  if (!value) return true;
  if (value.type === "Literal") return value.value !== "false" && value.value !== false;
  if (value.type === "JSXExpressionContainer" && value.expression.type === "Literal") {
    return value.expression.value !== false && value.expression.value !== "false";
  }
  return true;
}

module.exports = {
  parseFile,
  walk,
  walkElements,
  elementName,
  isIntrinsic,
  attributeName,
  attributeValue,
  attributeNames,
  attributeNode,
  attributeIsOn,
  literalText,
  propertyKey,
};
