import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";

import postcss, { type Rule, type Container, type Declaration } from "postcss";

/**
 * lg-hive-office-3537 — THE CLASS, parsed rather than measured.
 *
 * A container-query BLOCK length (`cqh`, `cqb`, `cqmin`, `cqmax`) resolves to
 * **0**, not to the rendered height, whenever its size container's block axis
 * is indefinite — and `min-height` does NOT make it definite. A box sized from
 * one therefore vanishes inside a host that still measures hundreds of pixels
 * tall: every child is in the DOM, every image is loaded, and
 * `getBoundingClientRect()` on the host agrees with the eye while the child
 * reports 0 x 0. That is the defect this ticket fixes on `.hive-css--rooms`,
 * and this file is the half of the fix that keeps it from coming back
 * anywhere in `client/src`.
 *
 * jsdom lays nothing out, so this cannot assert a measured box — a browser
 * probe (`client/scripts/probe-hive-floor-letterbox.mjs`) carries that half.
 * What a parser CAN answer is the two text shapes the collapse needs:
 *
 *   A. any declaration whose value uses a container-query block-axis length;
 *   B. any `container-type: size` rule whose OWN declarations give no definite
 *      block size.
 *
 * `cqw`/`cqi` are NOT in the class: an inline-size container's inline axis is
 * always definite, so the ten `container-type: inline-size` rules in
 * `client/src` cannot collapse. `cqmin`/`cqmax` ARE, because both take the
 * block axis as a candidate.
 *
 * Those two shapes are the CSS half. The TypeScript half below walks the same
 * tree for `.ts`/`.tsx` and flags the same block-axis units written into a
 * STRING a module hands to the DOM — `client/src/lib/hive/coords.ts:25` is the
 * only one that exists, and the arm is a net rather than a migration: it must
 * go red the moment a second one appears. There is no shape B in TypeScript,
 * because nothing in `client/src` writes a `container-type` from code.
 *
 * A rule opts out with `/* cq-definite-ok: <reason> *\/` INSIDE that rule. The
 * marker alone waives nothing — a reason a reviewer can check is the point, so
 * a bare marker fails. The predicate is deliberately TEXT-LOCAL: it does not
 * union declarations across rules that happen to match the same element. A
 * selector-matching heuristic in a text parser is the next defect in this
 * family rather than a fix for it (ticket out-of-scope), which is why
 * `.hive-css--rooms` — whose `position: absolute` lives in the separate
 * `.hive-css` rule — carries a stated reason instead.
 *
 * The cases below the two pinned ones exist because the pinned ones are a
 * whole-tree scan: if the walker found no files, or the predicate matched
 * nothing, both would pass in silence. Each names the wrong implementation it
 * kills.
 */

const CLIENT_SRC = path.resolve(__dirname, "../../../src");

/**
 * A CSS number written immediately before a container-query unit.
 *
 * The number prefix is `-?(?:[0-9]|\.[0-9])`, not a bare `[0-9]`, because
 * `.5cqh` and `-5cqb` are legal CSS lengths and collapse exactly like
 * `100cqh` — and `client/src` already writes negative lengths as an everyday
 * idiom, so a census that only sees a leading digit has a hole in it the
 * stylesheets can walk through.
 *
 * The lookbehind still refuses a preceding word character, dot or hyphen, so
 * an identifier is never read as a length: `.cqh-thing`, `--my-cqh` and
 * `acqh` stay unflagged. The sign the number may carry is matched BY this
 * pattern rather than allowed in front of it, which is what keeps those two
 * jobs from fighting — `var(--size-2cqh)` is still an identifier, because its
 * digit is preceded by a hyphen this pattern never consumed.
 *
 * Both axes share it so the block-axis predicate and the inline-axis census
 * below cannot drift apart: a hole fixed in one would otherwise survive in
 * the other.
 */
const cqUnitPattern = (units: string) =>
  new RegExp(String.raw`(?<![\w.-])-?(?:[0-9]|\.[0-9])[\w.]*cq(?:${units})\b`, "i");

const BLOCK_AXIS_UNIT = cqUnitPattern("h|b|min|max");
const INLINE_AXIS_UNIT = cqUnitPattern("w|i");
const WAIVER = /^cq-definite-ok:(.*)$/is;

/** Intrinsic / unresolved keywords: a block size that is not a used length. */
const INDEFINITE_KEYWORDS = new Set([
  "auto",
  "fit-content",
  "min-content",
  "max-content",
  "inherit",
  "initial",
  "unset",
  "revert",
  "revert-layer",
]);

interface Finding {
  file: string;
  line: number;
  selector: string;
  detail: string;
}

function listFiles(dir: string, keep: (name: string) => boolean): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listFiles(full, keep));
    else if (keep(entry.name)) out.push(full);
  }
  return out.sort();
}

const listCssFiles = (dir: string) => listFiles(dir, (name) => name.endsWith(".css"));

/**
 * The guard's own file, and the ONLY path the TypeScript walk excludes: it
 * carries deliberate `100cqh` fixture strings. Excluding every `__tests__`
 * directory instead would reproduce this very defect one directory wider,
 * which is why a case below pins that a fixture under a DIFFERENT `__tests__`
 * directory is still walked (spec A13).
 */
const GUARD_OWN_FILE = path.join(CLIENT_SRC, "test/__tests__/containerQueryDefiniteness.test.ts");

const listTsFiles = (dir: string) =>
  listFiles(dir, (name) => name.endsWith(".ts") || name.endsWith(".tsx")).filter(
    (file) => file !== GUARD_OWN_FILE,
  );

/**
 * The waiver on a rule, or null. An empty or whitespace-only reason is NOT a
 * waiver: the marker is not the claim, the reason is.
 */
export function waiverReason(rule: Container): string | null {
  for (const node of rule.nodes ?? []) {
    if (node.type !== "comment") continue;
    const match = WAIVER.exec(node.text.trim());
    if (match && match[1].trim().length > 0) return match[1].trim();
  }
  return null;
}

function ownDeclarations(rule: Container): Declaration[] {
  return (rule.nodes ?? []).filter((n): n is Declaration => n.type === "decl");
}

/** The last value declared for `prop` in this rule's own body, lowercased. */
function lastValue(decls: Declaration[], prop: string): string | null {
  let found: string | null = null;
  for (const decl of decls) {
    if (decl.prop.toLowerCase() === prop) found = decl.value.trim().toLowerCase();
  }
  return found;
}

function isDefiniteLength(value: string): boolean {
  if (INDEFINITE_KEYWORDS.has(value)) return false;
  // A percentage resolves against the parent's block size, which is the very
  // thing that is indefinite here; a container-query length is the defect.
  if (value.includes("%")) return false;
  if (/[0-9][\w.]*cq[a-z]+/i.test(value)) return false;
  return value.length > 0;
}

/** The block-axis parts of an `inset` shorthand: [top, bottom]. */
function insetBlockParts(value: string): [string, string] {
  const parts = value.split(/\s+/).filter(Boolean);
  if (parts.length === 1) return [parts[0], parts[0]];
  if (parts.length === 2) return [parts[0], parts[0]];
  if (parts.length === 3) return [parts[0], parts[2]];
  return [parts[0], parts[2]];
}

/**
 * Does this rule's OWN body give it a definite block size? Either a `height`
 * / `block-size` that is a real length, or out-of-flow positioning with both
 * block-axis insets resolved.
 */
export function hasOwnDefiniteBlockSize(rule: Container): boolean {
  const decls = ownDeclarations(rule);

  for (const prop of ["height", "block-size"]) {
    const value = lastValue(decls, prop);
    if (value !== null && isDefiniteLength(value)) return true;
  }

  const position = lastValue(decls, "position");
  if (position !== "absolute" && position !== "fixed") return false;

  const insetBlock = lastValue(decls, "inset-block");
  if (insetBlock !== null) {
    const parts = insetBlock.split(/\s+/).filter(Boolean);
    const [start, end] = parts.length === 1 ? [parts[0], parts[0]] : [parts[0], parts[1]];
    if (isDefiniteLength(start) && isDefiniteLength(end)) return true;
  }

  const inset = lastValue(decls, "inset");
  if (inset !== null) {
    const [top, bottom] = insetBlockParts(inset);
    if (isDefiniteLength(top) && isDefiniteLength(bottom)) return true;
  }

  const top = lastValue(decls, "top") ?? lastValue(decls, "inset-block-start");
  const bottom = lastValue(decls, "bottom") ?? lastValue(decls, "inset-block-end");
  return top !== null && bottom !== null && isDefiniteLength(top) && isDefiniteLength(bottom);
}

/** Is this a `container-type: size` rule (NOT `inline-size`, NOT `normal`)? */
export function declaresSizeContainer(rule: Container): boolean {
  const decls = ownDeclarations(rule);
  const type = lastValue(decls, "container-type");
  if (type !== null) return type.split(/[\s/]+/).includes("size");
  // The `container` shorthand: `<name> / <type>`.
  const shorthand = lastValue(decls, "container");
  if (shorthand === null) return false;
  const afterSlash = shorthand.split("/")[1];
  return afterSlash !== undefined && afterSlash.split(/\s+/).filter(Boolean).includes("size");
}

/** Shape A: container-query block-axis lengths with no waived reason. */
export function findBlockAxisLengths(css: string, file: string): Finding[] {
  const findings: Finding[] = [];
  postcss.parse(css, { from: file }).walkDecls((decl) => {
    if (!BLOCK_AXIS_UNIT.test(decl.value)) return;
    const parent = decl.parent;
    if (parent !== undefined && parent.type === "rule" && waiverReason(parent) !== null) return;
    findings.push({
      file,
      line: decl.source?.start?.line ?? 0,
      selector: parent !== undefined && parent.type === "rule" ? (parent as Rule).selector : "(top level)",
      detail: `${decl.prop}: ${decl.value}`,
    });
  });
  return findings;
}

/** Shape B: size containers with no definite block size of their own. */
export function findIndefiniteSizeContainers(css: string, file: string): Finding[] {
  const findings: Finding[] = [];
  postcss.parse(css, { from: file }).walkRules((rule) => {
    if (!declaresSizeContainer(rule)) return;
    if (hasOwnDefiniteBlockSize(rule)) return;
    if (waiverReason(rule) !== null) return;
    findings.push({
      file,
      line: rule.source?.start?.line ?? 0,
      selector: rule.selector,
      detail: "container-type: size with no definite block size in its own declarations",
    });
  });
  return findings;
}

// ── The TypeScript half: the same units, written into a string from code ──

/**
 * `${y}cqh` carries NO digit before the unit, so `BLOCK_AXIS_UNIT` — which
 * requires a number prefix — does not match it. That is not a detail: it is
 * the mutant this arm exists to kill. An arm that reuses the numeric pattern
 * unchanged is green against today's unfixed `coords.ts` and catches nothing
 * that exists, so the interpolated shape is matched separately.
 */
const BLOCK_AXIS_INTERPOLATED = /\}\s*cq(?:h|b|min|max)\b/i;

/** `"" + y + "cqh"` — interpolation's older cousin. Scanned over whole source. */
const BLOCK_AXIS_CONCATENATED = /\+\s*["'`]\s*cq(?:h|b|min|max)\b/gi;

/** A `/`-initial token is a regex literal, not division, after one of these. */
const REGEX_PRECEDERS = new Set("=(,:[!&|?{};+-*%^~".split(""));
const REGEX_PRECEDING_KEYWORDS = new Set([
  "return",
  "typeof",
  "instanceof",
  "in",
  "of",
  "case",
  "do",
  "else",
  "yield",
  "await",
  "new",
  "delete",
  "void",
]);

interface TsComment {
  startLine: number;
  endLine: number;
  body: string;
}

interface TsScan {
  /** Source with every comment blanked out, newlines and offsets preserved. */
  stripped: string;
  /** Every string, template and char-quoted literal, raw, with its own line. */
  literals: { line: number; raw: string }[];
  /** Comment bodies (markers removed) indexed by every line they touch. */
  commentsByLine: Map<number, string[]>;
  /** Lines carrying any non-comment, non-whitespace content. */
  codeLines: Set<number>;
}

/**
 * One pass over a TypeScript source that separates comments from literals.
 *
 * Both halves are load-bearing, not hygiene:
 *
 *  - **Comments must be stripped before literals are tokenized.** `coords.ts`
 *    documents its own return value in a block comment that spells `` `cqh` ``
 *    in BACKTICKS. A scanner that tokenizes template literals over raw text
 *    reads that doc comment as a template literal and reports a false positive
 *    on the one file this criterion exists for — and the obvious repair for
 *    that red is to exclude `coords.ts`, which would silently undo the whole
 *    widening (spec A19).
 *  - **Regex literals must be recognised.** `/'/` contains an unterminated
 *    quote; a scanner that tracks quotes without knowing about regexes
 *    desyncs there and reads the rest of the file as one giant string.
 *    `<` and a bare `>` are deliberately NOT regex openers, because in a
 *    `.tsx` file they open and close JSX far more often than they precede a
 *    regex: left in, `</div>…</span>` reads as a regex literal and swallows
 *    every attribute string between the two tags. `=>` IS one — `(w) => /re/`
 *    is the commonest regex position in this repo, and dropping it desynced
 *    four real files.
 *
 * A `'` in JSX TEXT ("Couldn't check…") is read as a string opener and has no
 * close; `consumeString` therefore gives up at the newline rather than
 * swallowing the file. The recovery is bounded to one line, and a real
 * literal later on that line is still inside the span it returns.
 *
 * Known limit, stated rather than hidden: a comment INSIDE a template
 * literal's `${}` span stays part of that literal's raw text. No such comment
 * exists in `client/src`, and the shape it would false-positive on is a
 * block-axis unit written inside an interpolation's comment.
 */
export function scanTypeScript(src: string): TsScan {
  const comments: TsComment[] = [];
  const literals: { line: number; raw: string }[] = [];
  const out: string[] = [];
  const n = src.length;

  const lineStarts = [0];
  for (let k = 0; k < n; k += 1) if (src[k] === "\n") lineStarts.push(k + 1);
  const lineOf = (offset: number): number => {
    let lo = 0;
    let hi = lineStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (lineStarts[mid] <= offset) lo = mid;
      else hi = mid - 1;
    }
    return lo + 1;
  };
  const blank = (text: string) => text.replace(/[^\n]/g, " ");

  /**
   * The end of a regex literal starting at `start`, or -1 if this `/` is
   * division. Only a `/` that closes before the next newline is a regex.
   *
   * Shared by the top level and by `${}` expressions deliberately: the bug
   * this shape causes is invisible at the top level. `${s.replace(/`/g, "")}`
   * puts a BACKTICK inside a regex inside an interpolation, and an expression
   * scanner without this reads that backtick as a nested template and runs to
   * the end of the file.
   */
  const regexEnd = (start: number, lastSig: string, prevSig: string, word: string): number => {
    const opens =
      lastSig === "" ||
      REGEX_PRECEDERS.has(lastSig) ||
      (lastSig === ">" && prevSig === "=") ||
      REGEX_PRECEDING_KEYWORDS.has(word);
    if (!opens) return -1;
    let k = start + 1;
    let inClass = false;
    while (k < n && src[k] !== "\n") {
      if (src[k] === "\\") k += 2;
      else if (src[k] === "[") (inClass = true), (k += 1);
      else if (src[k] === "]") (inClass = false), (k += 1);
      else if (src[k] === "/" && !inClass) return k + 1;
      else k += 1;
    }
    return -1;
  };

  const consumeString = (start: number): number => {
    const quote = src[start];
    let k = start + 1;
    while (k < n) {
      if (src[k] === "\\") k += 2;
      else if (src[k] === quote) return k + 1;
      else if (src[k] === "\n") return k; // unterminated: do not swallow the file
      else k += 1;
    }
    return n;
  };

  const consumeTemplate = (start: number): number => {
    let k = start + 1;
    while (k < n) {
      const c = src[k];
      if (c === "\\") k += 2;
      else if (c === "`") return k + 1;
      else if (c === "$" && src[k + 1] === "{") k = consumeExpr(k + 2);
      else k += 1;
    }
    return n;
  };

  /** From just after `${`, to just after the brace that closes it. */
  const consumeExpr = (start: number): number => {
    let k = start;
    let depth = 1;
    let lastSig = "";
    let prevSig = "";
    let word = "";
    while (k < n) {
      const c = src[k];
      if (c === "{") depth += 1;
      else if (c === "}") {
        depth -= 1;
        if (depth === 0) return k + 1;
      } else if (c === "`") {
        k = consumeTemplate(k);
        prevSig = lastSig;
        lastSig = "`";
        word = "";
        continue;
      } else if (c === "'" || c === '"') {
        k = consumeString(k);
        prevSig = lastSig;
        lastSig = c;
        word = "";
        continue;
      } else if (c === "/" && src[k + 1] === "/") {
        const stop = src.indexOf("\n", k);
        k = stop === -1 ? n : stop;
        continue;
      } else if (c === "/" && src[k + 1] === "*") {
        const stop = src.indexOf("*/", k + 2);
        k = stop === -1 ? n : stop + 2;
        continue;
      } else if (c === "/") {
        const end = regexEnd(k, lastSig, prevSig, word);
        if (end !== -1) {
          k = end;
          prevSig = lastSig;
          lastSig = "/";
          word = "";
          continue;
        }
      }
      if (!/\s/.test(c)) {
        prevSig = lastSig;
        lastSig = c;
        word = /[A-Za-z_$]/.test(c) ? word + c : "";
      }
      k += 1;
    }
    return n;
  };

  let lastSignificant = "";
  let prevSignificant = "";
  let lastWord = "";
  let i = 0;

  const noteSignificant = (ch: string) => {
    prevSignificant = lastSignificant;
    lastSignificant = ch;
  };

  while (i < n) {
    const c = src[i];
    const d = src[i + 1];

    if (c === "/" && d === "/") {
      const stop = src.indexOf("\n", i) === -1 ? n : src.indexOf("\n", i);
      const line = lineOf(i);
      comments.push({ startLine: line, endLine: line, body: src.slice(i + 2, stop) });
      out.push(blank(src.slice(i, stop)));
      i = stop;
      continue;
    }

    if (c === "/" && d === "*") {
      const close = src.indexOf("*/", i + 2);
      const stop = close === -1 ? n : close + 2;
      comments.push({
        startLine: lineOf(i),
        endLine: lineOf(stop - 1),
        body: src.slice(i + 2, close === -1 ? n : close),
      });
      out.push(blank(src.slice(i, stop)));
      i = stop;
      continue;
    }

    if (c === "'" || c === '"') {
      const stop = consumeString(i);
      literals.push({ line: lineOf(i), raw: src.slice(i, stop) });
      out.push(src.slice(i, stop));
      noteSignificant(src[stop - 1]);
      lastWord = "";
      i = stop;
      continue;
    }

    if (c === "`") {
      const stop = consumeTemplate(i);
      literals.push({ line: lineOf(i), raw: src.slice(i, stop) });
      out.push(src.slice(i, stop));
      noteSignificant("`");
      lastWord = "";
      i = stop;
      continue;
    }

    if (c === "/") {
      const end = regexEnd(i, lastSignificant, prevSignificant, lastWord);
      if (end !== -1) {
        out.push(src.slice(i, end));
        noteSignificant("/");
        lastWord = "";
        i = end;
        continue;
      }
      // Not a regex: division, and it falls through to the plain-char path.
    }

    // Per-character, over ~1700 files: charCode tests, not regexes.
    out.push(c);
    const code = src.charCodeAt(i);
    const isSpace = code === 32 || code === 9 || code === 10 || code === 13;
    if (!isSpace) {
      noteSignificant(c);
      const isWord =
        (code >= 97 && code <= 122) ||
        (code >= 65 && code <= 90) ||
        code === 95 ||
        code === 36 ||
        (code >= 48 && code <= 57 && lastWord.length > 0);
      lastWord = isWord ? lastWord + c : "";
    }
    i += 1;
  }

  const stripped = out.join("");
  const commentsByLine = new Map<number, string[]>();
  for (const comment of comments) {
    for (let line = comment.startLine; line <= comment.endLine; line += 1) {
      const at = commentsByLine.get(line) ?? [];
      at.push(comment.body);
      commentsByLine.set(line, at);
    }
  }
  const codeLines = new Set<number>();
  stripped.split("\n").forEach((text, index) => {
    if (text.trim().length > 0) codeLines.add(index + 1);
  });

  return { stripped, literals, commentsByLine, codeLines };
}

/**
 * The waiver covering `line`: one on the line itself, or on the contiguous run
 * of comment-only lines immediately above it. A blank line or a line of code
 * ends the run — a waiver three statements up waives nothing.
 */
function tsWaiverReason(scan: TsScan, line: number): string | null {
  const check = (bodies: string[] | undefined): string | null => {
    for (const body of bodies ?? []) {
      const match = WAIVER.exec(body.trim());
      if (match && match[1].trim().length > 0) return match[1].trim();
    }
    return null;
  };
  const here = check(scan.commentsByLine.get(line));
  if (here !== null) return here;
  for (let above = line - 1; above >= 1; above -= 1) {
    if (scan.codeLines.has(above)) break;
    const bodies = scan.commentsByLine.get(above);
    if (bodies === undefined) break;
    const found = check(bodies);
    if (found !== null) return found;
  }
  return null;
}

/**
 * Shape A in TypeScript: a container-query block-axis length written into a
 * string literal, with no `cq-definite-ok: <reason>` beside it.
 *
 * `cqw`/`cqi` are not flagged here either — `coords.ts:25` writes BOTH axes in
 * one literal, and only its block half is in the class.
 */
export function findTsBlockAxisLengths(source: string, file: string): Finding[] {
  const scan = scanTypeScript(source);
  const findings: Finding[] = [];

  for (const literal of scan.literals) {
    const numeric = BLOCK_AXIS_UNIT.exec(literal.raw);
    const interpolated = BLOCK_AXIS_INTERPOLATED.exec(literal.raw);
    const hit = numeric ?? interpolated;
    if (hit === null) continue;
    const line = literal.line + (literal.raw.slice(0, hit.index).match(/\n/g)?.length ?? 0);
    if (tsWaiverReason(scan, line) !== null) continue;
    findings.push({
      file,
      line,
      selector: numeric !== null ? "block-axis length" : "interpolated block-axis unit",
      detail: hit[0],
    });
  }

  for (const hit of scan.stripped.matchAll(BLOCK_AXIS_CONCATENATED)) {
    const line = (scan.stripped.slice(0, hit.index).match(/\n/g)?.length ?? 0) + 1;
    if (tsWaiverReason(scan, line) !== null) continue;
    findings.push({ file, line, selector: "concatenated block-axis unit", detail: hit[0] });
  }

  return findings.sort((a, b) => a.line - b.line);
}

function render(findings: Finding[]): string {
  return findings
    .map((f) => `${path.relative(CLIENT_SRC, f.file)}:${f.line}  ${f.selector}  — ${f.detail}`)
    .join("\n");
}

// Read the tree once: 139 stylesheets, parsed per shape below.
const cssFiles = listCssFiles(CLIENT_SRC);
const sources = new Map(cssFiles.map((file) => [file, readFileSync(file, "utf8")]));

describe("container-query definiteness across client/src stylesheets", () => {
  test("no client stylesheet reads a container-query block-axis length without a cq-definite-ok reason", () => {
    const findings = cssFiles.flatMap((file) =>
      findBlockAxisLengths(sources.get(file) as string, file),
    );
    expect(render(findings)).toBe("");
  });

  test("every container-type: size rule declares a definite block size", () => {
    const findings = cssFiles.flatMap((file) =>
      findIndefiniteSizeContainers(sources.get(file) as string, file),
    );
    expect(render(findings)).toBe("");
  });

  // ── The scan itself, so neither case above can pass by finding nothing ──

  test("the walker reaches the whole stylesheet tree, so an empty scan cannot pass", () => {
    // Kills: a glob that resolves to [], or a walker that never recurses.
    expect(cssFiles.length).toBeGreaterThan(100);
    const relative = cssFiles.map((f) => path.relative(CLIENT_SRC, f));
    expect(relative).toContain("components/dashboard/hive/HiveCssFloor.css");
    expect(relative).toContain("components/machine/MachineFloorView.css");
    expect(relative).toContain("dev/hiveFloorCases/HiveFloorCases.css");
    // Nested at three different depths, so a one-level readdir is not enough.
    expect(relative.some((f) => f.split(path.sep).length >= 4)).toBe(true);
  });

  test("the census this ticket was specced against still holds for inline-axis rules", () => {
    // Kills: widening the predicate to cqw/cqi, which would flag nine
    // inline-size rules that cannot collapse (ticket out-of-scope).
    const inlineOnly = cssFiles.filter((file) =>
      INLINE_AXIS_UNIT.test(sources.get(file) as string),
    );
    expect(inlineOnly.length).toBeGreaterThan(0);
    const flagged = inlineOnly.flatMap((file) =>
      findBlockAxisLengths(sources.get(file) as string, file),
    );
    // HiveCssFloor is the only file mixing both axes; every other cqw file is clean.
    expect(flagged.map((f) => path.relative(CLIENT_SRC, f.file))).toEqual(
      flagged.map(() => "components/dashboard/hive/HiveCssFloor.css"),
    );
  });

  test("this ticket's own rule has its block lengths REMOVED, not waived", () => {
    // Kills the one mutation the rest of this file cannot see: satisfying the
    // census above by pasting `/* cq-definite-ok: … */` into `.hive-css--rooms`
    // and changing nothing else. Both census tests go green, the floor still
    // collapses to 0 x 0 on an indefinite host, and the only instrument that
    // would notice — probe-hive-floor-letterbox.mjs — is not in CI, because
    // this repo has no playwright runner (ticket out-of-scope). A waiver is for
    // a rule that is SAFE for a stated reason; it is not a way to keep a
    // collapsing length.
    //
    // This deliberately does NOT forbid a waiver on the rule outright: after
    // the fix `.hive-css--rooms` is expected to carry one for shape B, because
    // its definiteness comes from `position: absolute` + `inset: 0` declared in
    // the sibling `.hive-css` rule (HiveCssFloor.css:13-16) and the predicate is
    // text-local by decision (spec A4, ticket out-of-scope). Shape B waived:
    // fine. A surviving block-axis length: never.
    const file = path.join(CLIENT_SRC, "components/dashboard/hive/HiveCssFloor.css");
    const offenders: string[] = [];
    postcss.parse(sources.get(file) as string, { from: file }).walkRules((rule) => {
      if (!rule.selector.includes(".hive-css--rooms")) return;
      rule.walkDecls((decl) => {
        if (BLOCK_AXIS_UNIT.test(decl.value)) {
          offenders.push(`${decl.source?.start?.line ?? 0}  ${decl.prop}: ${decl.value}`);
        }
      });
    });
    expect(offenders.join("\n")).toBe("");
  });
});

describe("shape A — the block-axis length predicate", () => {
  const at = (css: string) => findBlockAxisLengths(css, "fixture.css").map((f) => f.detail);

  test.each(["cqh", "cqb", "cqmin", "cqmax", "CQH", "CQMax"])(
    "flags %s, the units that take the block axis as a candidate",
    (unit) => {
      // Kills: a predicate that matches only `cqh`, the one unit this ticket saw.
      expect(at(`.a { height: 100${unit}; }`)).toHaveLength(1);
    },
  );

  test.each(["cqw", "cqi"])("does not flag %s, which has no block axis to be indefinite", (unit) => {
    // Kills: /cq[a-z]+/ — over-broad, and would red the ten inline-size rules.
    expect(at(`.a { width: 100${unit}; }`)).toHaveLength(0);
  });

  test("flags a block length nested in calc(), min() and a custom property", () => {
    // Kills: a predicate reading only the whole value, or only known props.
    expect(at(`.a { --tile: min(100cqw / 60, 100cqh / 50); }`)).toHaveLength(1);
    expect(at(`.a { width: min(100cqw, calc(100cqh * var(--r))); }`)).toHaveLength(1);
  });

  test("flags a block length written with a leading dot or a minus sign", () => {
    // Kills: a lookbehind that rejects `.` and `-` outright. Both begin a legal
    // CSS number, so `.5cqh` and `-5cqb` are block-axis lengths that collapse
    // exactly like `100cqh` — and this repo already writes 82 negative lengths
    // in client/src. AC4 says "any cqh/cqb/cqmin/cqmax length".
    expect(at(`.a { height: .5cqh; }`)).toHaveLength(1);
    expect(at(`.a { margin-top: -5cqb; }`)).toHaveLength(1);
    expect(at(`.a { height: calc(100% - .25cqmin); }`)).toHaveLength(1);
    // …while the identifier cases the lookbehind exists for stay unflagged.
    expect(at(`.cqh-thing { color: red; }`)).toHaveLength(0);
    expect(at(`.a { font-family: acqh; --my-cqh: 4px; }`)).toHaveLength(0);
  });

  test("does not flag an identifier that merely ends in the unit's letters", () => {
    // Kills: a bare /cqh/ substring search, which fires on class and var names.
    expect(at(`.cqh-thing { color: red; }`)).toHaveLength(0);
    expect(at(`.a { font-family: acqh; --my-cqh: 4px; }`)).toHaveLength(0);
  });

  test("flags a block length inside @media and @supports, not only at top level", () => {
    // Kills: a walker that only looks at root-level rules.
    expect(at(`@media (max-width: 640px) { .a { height: 50cqh; } }`)).toHaveLength(1);
    expect(at(`@supports (height: 1cqh) { .a { height: 50cqb; } }`)).toHaveLength(1);
  });

  test("a cq-definite-ok reason in the same rule waives it; a bare marker does not", () => {
    // Kills: accepting the marker without a reason — the reason is the claim.
    expect(at(`.a { /* cq-definite-ok: reads its own definite box */ height: 50cqh; }`)).toHaveLength(0);
    expect(at(`.a { /* cq-definite-ok: */ height: 50cqh; }`)).toHaveLength(1);
    expect(at(`.a { /* cq-definite-ok */ height: 50cqh; }`)).toHaveLength(1);
    expect(at(`.a { /* cq-definite-ok:    */ height: 50cqh; }`)).toHaveLength(1);
  });

  test("a waiver in a different rule does not waive this one", () => {
    // Kills: a file-scoped or sheet-scoped waiver lookup.
    const css = `.a { /* cq-definite-ok: a real reason */ color: red; } .b { height: 50cqh; }`;
    expect(at(css)).toHaveLength(1);
  });

  test("a near-miss marker is not a waiver", () => {
    // Kills: a loose /cq-definite-ok/ substring test.
    expect(at(`.a { /* cq-definite-maybe: hmm */ height: 50cqh; }`)).toHaveLength(1);
    expect(at(`.a { /* TODO cq-definite-ok: later */ height: 50cqh; }`)).toHaveLength(1);
  });

  test("reports every offending declaration in a rule, not just the first", () => {
    // Kills: a `return` where a `continue` belongs — the real rule had two.
    expect(at(`.a { width: 10cqh; height: 20cqh; }`)).toHaveLength(2);
  });

  test("names the file, line and selector it found, so a failure is actionable", () => {
    const [finding] = findBlockAxisLengths(`.a {\n  color: red;\n}\n.b {\n  height: 1cqh;\n}\n`, "f.css");
    expect(finding).toMatchObject({ file: "f.css", line: 5, selector: ".b" });
  });
});

describe("shape B — the size-container definiteness predicate", () => {
  const at = (css: string) => findIndefiniteSizeContainers(css, "fixture.css");

  test("flags a size container whose own body gives no block size", () => {
    expect(at(`.a { container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { container-type: size; min-height: 440px; flex: 1; }`)).toHaveLength(1);
  });

  test("min-height does not make a block axis definite — the defect's own shape", () => {
    // Kills: counting any *-height property. This exact rule is what collapsed.
    expect(at(`.a { container-type: size; flex: 1; min-height: 440px; }`)).toHaveLength(1);
  });

  test("does not flag container-type: inline-size or normal", () => {
    // Kills: a substring test for "size", which `inline-size` contains.
    expect(at(`.a { container-type: inline-size; }`)).toHaveLength(0);
    expect(at(`.a { container-type: normal; }`)).toHaveLength(0);
  });

  test("accepts a definite height, including clamp/min/calc of absolute or viewport units", () => {
    expect(at(`.a { container-type: size; height: 440px; }`)).toHaveLength(0);
    expect(at(`.a { container-type: size; height: clamp(360px, 46vh, 620px); }`)).toHaveLength(0);
    expect(at(`.a { container-type: size; block-size: calc(100vh - 40px); }`)).toHaveLength(0);
  });

  test("rejects height: auto, a percentage height, and an intrinsic keyword", () => {
    // Kills: "any height declaration counts" — `height: auto; aspect-ratio: …`
    // is the shape ui-design D2 rejected for the office host.
    expect(at(`.a { container-type: size; height: auto; aspect-ratio: 1.52; }`)).toHaveLength(1);
    expect(at(`.a { container-type: size; height: 100%; }`)).toHaveLength(1);
    expect(at(`.a { container-type: size; height: fit-content; }`)).toHaveLength(1);
    expect(at(`.a { container-type: size; height: calc(100% - 8px); }`)).toHaveLength(1);
  });

  test("a height in container-query units is not a definite height", () => {
    // Kills: isDefinite() that only excludes auto and %. This is circular sizing.
    expect(at(`.a { container-type: size; height: 100cqh; }`)).toHaveLength(1);
  });

  test("the last declaration wins", () => {
    // Kills: a first-match scan, which a later `height: auto` overrides.
    expect(at(`.a { container-type: size; height: 300px; height: auto; }`)).toHaveLength(1);
    expect(at(`.a { container-type: size; height: auto; height: 300px; }`)).toHaveLength(0);
    expect(at(`.a { container-type: inline-size; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { container-type: size; container-type: inline-size; }`)).toHaveLength(0);
  });

  test("out-of-flow with both block insets resolved is definite", () => {
    expect(at(`.a { position: absolute; inset: 0; container-type: size; }`)).toHaveLength(0);
    expect(at(`.a { position: fixed; inset: 4px 8px; container-type: size; }`)).toHaveLength(0);
    expect(at(`.a { position: absolute; top: 0; bottom: 0; container-type: size; }`)).toHaveLength(0);
    expect(at(`.a { position: absolute; inset-block: 0; container-type: size; }`)).toHaveLength(0);
  });

  test("one inset alone, or an auto inset, is not definite", () => {
    // Kills: "position: absolute is enough", and a shorthand parser that reads
    // only the first value of `inset: 0 auto` style forms.
    expect(at(`.a { position: absolute; top: 0; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { position: absolute; inset: auto; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { position: absolute; top: 0; bottom: auto; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { position: absolute; inset: 0 0 auto 0; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { position: absolute; inset: auto 0 0; container-type: size; }`)).toHaveLength(1);
  });

  test("insets without out-of-flow positioning resolve to nothing", () => {
    // Kills: reading insets while ignoring `position`.
    expect(at(`.a { position: relative; inset: 0; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { inset: 0; container-type: size; }`)).toHaveLength(1);
    expect(at(`.a { position: static; inset: 0; container-type: size; }`)).toHaveLength(1);
  });

  test("a definiteness claim from a sibling rule does not count — the predicate is text-local", () => {
    // This is why .hive-css--rooms carries a waiver rather than relying on the
    // `position: absolute` that .hive-css declares on the same element.
    const css = `.x { position: absolute; inset: 0; } .x.y { container-type: size; }`;
    expect(at(css)).toHaveLength(1);
  });

  test("a cq-definite-ok reason waives shape B; a bare marker does not", () => {
    expect(at(`.a { /* cq-definite-ok: absolute+inset:0 from .hive-css */ container-type: size; }`)).toHaveLength(0);
    expect(at(`.a { /* cq-definite-ok: */ container-type: size; }`)).toHaveLength(1);
  });

  test("the container shorthand's size type is caught too", () => {
    // Kills: reading only `container-type`, leaving the shorthand a back door.
    expect(at(`.a { container: floor / size; }`)).toHaveLength(1);
    expect(at(`.a { container: floor / inline-size; }`)).toHaveLength(0);
    expect(at(`.a { container: floor / size; height: 200px; }`)).toHaveLength(0);
  });

  test("flags a size container inside @media, not only at top level", () => {
    expect(at(`@media (max-width: 640px) { .a { container-type: size; } }`)).toHaveLength(1);
  });

  test("is deterministic: the same stylesheet gives the same findings twice", () => {
    const css = `.a { container-type: size; } .b { height: 1cqh; }`;
    expect(findIndefiniteSizeContainers(css, "f.css")).toEqual(findIndefiniteSizeContainers(css, "f.css"));
    expect(findBlockAxisLengths(css, "f.css")).toEqual(findBlockAxisLengths(css, "f.css"));
  });
});

// Read the TypeScript tree once. Files with no `cq` anywhere cannot match
// either shape, so they are skipped before the tokenizer sees them — the
// walk is ~1700 files and only a handful are ever scanned.
const tsFiles = listTsFiles(CLIENT_SRC);
const tsCandidates = tsFiles
  .map((file) => [file, readFileSync(file, "utf8")] as const)
  .filter(([, text]) => /cq/i.test(text));

describe("container-query definiteness across client/src TypeScript", () => {
  test("no client module writes a container-query block-axis length into a string without a cq-definite-ok reason", () => {
    // AC4 shape A, TypeScript arm. A stylesheet is not the writer set: a
    // module that hands `100cqh` to the DOM collapses identically, and
    // lib/hive/coords.ts:25 is the one that exists.
    const findings = tsCandidates.flatMap(([file, text]) => findTsBlockAxisLengths(text, file));
    expect(render(findings)).toBe("");
  });

  test("the TypeScript walker reaches the whole tree, so an empty scan cannot pass", () => {
    // Kills: a glob that resolves to [], a walker that never recurses, or a
    // `cq` prefilter that drops everything.
    expect(tsFiles.length).toBeGreaterThan(500);
    const relative = tsFiles.map((f) => path.relative(CLIENT_SRC, f));
    expect(relative).toContain("lib/hive/coords.ts");
    expect(relative.some((f) => f.endsWith(".tsx") && f.split(path.sep).length >= 3)).toBe(true);
    expect(tsCandidates.length).toBeGreaterThan(0);
  });

  test("exactly one path is excluded from the walk — this file, not every __tests__ dir", () => {
    // Kills: a blanket `**/__tests__/**` exclusion, which would reproduce this
    // defect one directory wider (spec A13). Nothing else is skipped.
    const relative = tsFiles.map((f) => path.relative(CLIENT_SRC, f));
    expect(relative).not.toContain(path.join("test", "__tests__", "containerQueryDefiniteness.test.ts"));
    const otherTestDirs = relative.filter(
      (f) => f.split(path.sep).includes("__tests__") && f !== path.join("test", "__tests__", "containerQueryDefiniteness.test.ts"),
    );
    expect(otherTestDirs.length).toBeGreaterThan(10);
    expect(otherTestDirs.some((f) => f.startsWith(`components${path.sep}`))).toBe(true);
  });

  test("no SECOND TypeScript writer is admitted beside coords.ts, waived or not", () => {
    // Kills: an arm that grows a second waived writer unnoticed. The test
    // above only sees UNWAIVED literals, and a waived one is indistinguishable
    // from an unexamined one from the outside — so the set of files carrying a
    // block-axis literal AT ALL is pinned here.
    //
    // It is pinned as "nothing but coords.ts", not as "exactly coords.ts":
    // AC8 allows either the waiver or rewriting `tileTranslate` off the block
    // axis, and an equality assertion would forbid the rewrite the criterion
    // explicitly permits.
    const carriers = tsCandidates
      .filter(([, text]) =>
        scanTypeScript(text).literals.some(
          (l) => BLOCK_AXIS_UNIT.test(l.raw) || BLOCK_AXIS_INTERPOLATED.test(l.raw),
        ),
      )
      .map(([file]) => path.relative(CLIENT_SRC, file));
    expect(carriers.filter((f) => f !== "lib/hive/coords.ts")).toEqual([]);
  });
});

describe("the TypeScript arm's predicate", () => {
  const at = (ts: string) => findTsBlockAxisLengths(ts, "fixture.ts").map((f) => f.detail);

  test("flags an interpolated unit with no digit before it — the mutant that kills this arm", () => {
    // Kills: reusing BLOCK_AXIS_UNIT unchanged. `${y}cqh` has no number
    // prefix, so the numeric pattern misses it — an arm built only on that
    // pattern is GREEN against today's unfixed coords.ts while catching
    // nothing that exists.
    expect(at("const t = `${x}cqw ${y}cqh`;")).toHaveLength(1);
    expect(at("const t = `${y}cqb`;")).toHaveLength(1);
    expect(at("const t = `${y} cqmin`;")).toHaveLength(1);
  });

  test("flags a plain numeric block length in a string", () => {
    // Kills: an arm that only looks for interpolation.
    expect(at(`const h = "100cqh";`)).toHaveLength(1);
    expect(at(`const h = '.5cqb';`)).toHaveLength(1);
    expect(at("const h = `calc(100% - 2cqmax)`;")).toHaveLength(1);
  });

  test("flags the concatenated form", () => {
    // Kills: an arm that reads template literals and nothing else.
    expect(at(`const h = "" + y + "cqh";`)).toHaveLength(1);
  });

  test("does not flag the inline axis, in either form", () => {
    // Kills: dropping the axis distinction, which would red coords.ts's cqw
    // half and the ten inline-size rules' TS cousins (ticket out-of-scope).
    expect(at("const t = `${x}cqw`;")).toHaveLength(0);
    expect(at(`const t = "100cqi";`)).toHaveLength(0);
    expect(at(`const t = "" + x + "cqw";`)).toHaveLength(0);
  });

  test("does not flag a unit that appears only inside a comment", () => {
    // Kills: scanning raw text. coords.ts:16 documents its return value as
    // `cqw`/`cqh` in BACKTICKS inside a block comment — the live false
    // positive that would otherwise get coords.ts excluded (spec A19).
    expect(at("// returns 100cqh\nconst a = 1;")).toHaveLength(0);
    expect(at("/** in container units (`cqw`/`cqh`). */\nconst a = 1;")).toHaveLength(0);
    expect(at("/* `${y}cqh` is what this used to return */\nconst a = 1;")).toHaveLength(0);
  });

  test("does not flag an identifier that merely ends in the unit's letters", () => {
    // Kills: a bare /cqh/ substring search over literals.
    expect(at(`const a = "my-cqh-class";`)).toHaveLength(0);
    expect(at(`const a = "acqh";`)).toHaveLength(0);
  });

  test("a cq-definite-ok reason beside the literal waives it; a bare marker does not", () => {
    // Kills: accepting the marker without a reason, so a second TS writer
    // could be admitted silently beside the first (AC8).
    expect(at("const t = `${y}cqh`; // cq-definite-ok: the host's block axis is definite")).toHaveLength(0);
    expect(at("// cq-definite-ok: the host's block axis is definite\nconst t = `${y}cqh`;")).toHaveLength(0);
    expect(at("/* cq-definite-ok: absolute + inset: 0 */\nconst t = `${y}cqh`;")).toHaveLength(0);
    expect(at("const t = `${y}cqh`; // cq-definite-ok:")).toHaveLength(1);
    expect(at("const t = `${y}cqh`; // cq-definite-ok")).toHaveLength(1);
    expect(at("// cq-definite-ok:   \nconst t = `${y}cqh`;")).toHaveLength(1);
  });

  test("a waiver separated by a blank line or a statement waives nothing", () => {
    // Kills: an upward search that skips blank lines or counts N lines back,
    // which would let one stale waiver cover the whole file.
    expect(at("// cq-definite-ok: a real reason\n\nconst t = `${y}cqh`;")).toHaveLength(1);
    expect(at("// cq-definite-ok: a real reason\nconst a = 1;\nconst t = `${y}cqh`;")).toHaveLength(1);
    expect(at("const t = `${y}cqh`;\n// cq-definite-ok: a real reason")).toHaveLength(1);
  });

  test("a near-miss marker is not a waiver", () => {
    // Kills: a loose /cq-definite-ok/ substring test. Mirrors the CSS half.
    expect(at("// cq-definite-maybe: hmm\nconst t = `${y}cqh`;")).toHaveLength(1);
    expect(at("// TODO cq-definite-ok: later\nconst t = `${y}cqh`;")).toHaveLength(1);
  });

  test("a regex literal holding a quote does not desync the scanner", () => {
    // Kills: quote tracking with no notion of a regex. `/'/` leaves an
    // unterminated quote, and a naive scanner then reads the rest of the file
    // as one string — every literal after it, flagged or not, is lost.
    expect(at(`const re = /'/; const h = "100cqh";`)).toHaveLength(1);
    expect(at(`const re = /["']/g; const t = \`\${y}cqh\`;`)).toHaveLength(1);
    // …and division still parses as division.
    expect(at(`const r = a / b; const h = "100cqh";`)).toHaveLength(1);
  });

  test("an escaped quote inside a string does not desync the scanner", () => {
    // Kills: splitting on quotes instead of walking escapes.
    expect(at(`const a = 'it\\'s fine'; const h = "100cqh";`)).toHaveLength(1);
    expect(at(`const a = "a \\" b"; const h = '100cqh';`)).toHaveLength(1);
  });

  test("a nested template inside ${} does not end the outer literal early", () => {
    // Kills: scanning to the first backtick after the opener.
    expect(at("const t = `${cond ? `${a}px` : `0px`} ${y}cqh`;")).toHaveLength(1);
    expect(at("const t = `${cond ? `${a}px` : `0px`} ${y}cqw`;")).toHaveLength(0);
  });

  test("reports every offending literal, not just the first in a file", () => {
    // Kills: a `return` where a `continue` belongs.
    expect(at("const a = `${y}cqh`;\nconst b = `${z}cqb`;")).toHaveLength(2);
  });

  test("names the file and the line of the match, so a failure is actionable", () => {
    const [finding] = findTsBlockAxisLengths("const a = 1;\n\nconst t = `${y}cqh`;\n", "f.ts");
    expect(finding).toMatchObject({ file: "f.ts", line: 3 });
  });

  test("is deterministic: the same source gives the same findings twice", () => {
    const ts = "const t = `${y}cqh`;\nconst u = \"100cqb\";";
    expect(findTsBlockAxisLengths(ts, "f.ts")).toEqual(findTsBlockAxisLengths(ts, "f.ts"));
  });

  test("an empty file and a file with no literals are clean, not crashes", () => {
    // Kills: an index-arithmetic slip on the empty case.
    expect(at("")).toHaveLength(0);
    expect(at("const a = 1 + 2;")).toHaveLength(0);
    expect(at("const a = 'unterminated")).toHaveLength(0);
  });
});

describe("the TypeScript scanner against real-world shapes", () => {
  const at = (ts: string) => findTsBlockAxisLengths(ts, "fixture.tsx").map((f) => f.detail);

  test("JSX closing tags do not swallow the literals between them", () => {
    // Kills: `<` and `>` treated as regex openers. In `.tsx` they open and
    // close elements, so `</div><span className="a"></span>` reads as one
    // regex literal and every attribute string inside it disappears — along
    // with any `cqh` written there.
    expect(at('const a = <div></div>;\nconst h = "100cqh";')).toHaveLength(1);
    expect(at('const a = <p></p><span className="x"></span>;\nconst h = "100cqh";')).toHaveLength(1);
    expect(at('const a = <div style={{ height: "100cqh" }} />;')).toHaveLength(1);
    expect(at('const a = <br />;\nconst h = "100cqh";')).toHaveLength(1);
    expect(at("const a = <div>{/* cqh here is a comment */}</div>;")).toHaveLength(0);
  });

  test("a regex inside a ${} interpolation does not open a phantom template", () => {
    // Found by the sweep below, on components/memory/useReviewNow.ts:27.
    // `${s.replace(/`/g, "")}` puts a BACKTICK inside a regex inside an
    // interpolation. An expression scanner that knows about nested templates
    // but not about regexes reads that backtick as a template opener and runs
    // to the end of the file — every literal after line 27 vanished, which is
    // the silent-blindness this whole arm exists to prevent.
    expect(at('const m = `a ${s.replace(/`/g, "")} b`;\nconst h = "100cqh";')).toHaveLength(1);
    expect(at("const m = `a ${s.replace(/'/g, \"\")} b`;\nconst t = `${y}cqh`;")).toHaveLength(1);
  });

  test("an arrow function still opens a regex, though a bare > does not", () => {
    // Found by the sweep below, on lib/thinkingTrace.ts:136 and two others.
    // `(w) => /^["']?https?:/` is the commonest regex position in this repo;
    // dropping `>` wholesale for JSX's sake desynced all three.
    expect(at('const u = a.find((w) => /^["\']?https?:/.test(w));\nconst h = "100cqh";')).toHaveLength(1);
  });

  test("every TypeScript file in client/src tokenizes without the scanner desyncing", () => {
    // The whole-tree scan can only miss a writer silently, so this checks the
    // instrument rather than the tree: a desynced scanner runs off the end of
    // the file inside a literal it never closes, which is exactly the state a
    // mis-identified regex or an unhandled escape leaves it in.
    //
    // Kills: a scanner that is green on fixtures and blind on real `.tsx`.
    const runaway: string[] = [];
    for (const file of tsFiles) {
      const text = readFileSync(file, "utf8");
      const scan = scanTypeScript(text);
      expect(scan.stripped).toHaveLength(text.length);
      const last = scan.literals[scan.literals.length - 1];
      if (last === undefined) continue;
      const quote = last.raw[0];
      const closed = last.raw.length > 1 && last.raw.endsWith(quote);
      // A `'` in JSX text has no close and `consumeString` gives up at the
      // newline — bounded, and not a desync. Running to the END OF THE FILE
      // inside a literal is: everything after it is invisible.
      if (!closed && !last.raw.includes("\n")) continue;
      if (!closed) runaway.push(`${path.relative(CLIENT_SRC, file)}:${last.line}`);
    }
    expect(runaway).toEqual([]);
  });
});
