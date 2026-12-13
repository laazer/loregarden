#!/usr/bin/env node
/**
 * TypeScript/React organization guardrails for staged client files.
 *
 * Checks (on staged .ts/.tsx files):
 *   1. File size limit — only when this commit *grows* an already-over-limit file
 *      (a generated file — `AUTO-GENERATED` / `@generated` in its leading comment —
 *      is exempt: nobody can split what a generator writes; its size is the API's)
 *   2. No direct fetch/axios calls in .tsx — only on newly added lines
 *   3. Within-file duplicate function bodies (>= MIN_DUPLICATE_BODY_LINES)
 *   4. Cross-codebase DRY against the rest of client/src
 *   5. Barrel index.ts size limit (growth-only)
 *   6. No inline `instanceof Error` ternary — only on newly added lines
 *
 * Diff-scoped size/API rules match server py_organization_check.py so existing
 * debt (e.g. Dashboard.tsx) does not block unrelated edits.
 */

const fs = require("fs");
const path = require("path");
const os = require("os");
const crypto = require("crypto");

// Loaded the first time something actually parses: top-level, this `require`
// cost 455ms of every run — including the common stage transition that grades
// no `.ts`/`.tsx` file at all (808). gate_client_modules.cjs keeps it lazy.
const { EX_UNAVAILABLE, parse, preloadParser } = require("./gate_client_modules.cjs");
// The one answer to "what does this run examine", shared by every TypeScript
// gate. This file used to hold the resolver wrapper; it is infrastructure, not
// an organization rule, and four other gates needed it (lg-carry-product-3279).
const {
  TS_SOURCE_ROOT_CANDIDATES,
  UnexaminableError,
  isTestFile,
  parseArgv,
  resolveGateScope,
  runGate,
} = require("./ts_gate_scope.cjs");

const MAX_FILE_LINES = 1200;
const MAX_TSX_FILE_LINES = 1200;
const MAX_INDEX_LINES = 80;
const MIN_DUPLICATE_BODY_LINES = 8;

const API_CALL_PATTERNS = [/\bfetch\s*\(/, /\baxios\s*\./, /\baxios\s*\(/];

const ALLOW_INSTANCEOF = "ts-org: allow-instanceof";

/** Markers a generator leaves in a file's leading comment. Only the first few lines
 *  count, so a hand-written module cannot exempt itself with a stray mention. */
const GENERATED_MARKERS = ["AUTO-GENERATED", "@generated"];
const GENERATED_HEADER_LINES = 5;

const errors = [];

function isComponentFile(filePath) {
  return filePath.endsWith(".tsx");
}

function isIndexFile(filePath) {
  return path.basename(filePath) === "index.ts" || path.basename(filePath) === "index.tsx";
}

function isGeneratedFile(lines) {
  return lines
    .slice(0, GENERATED_HEADER_LINES)
    .some((line) => GENERATED_MARKERS.some((marker) => line.includes(marker)));
}

function parseFile(filePath, content) {
  try {
    return parse(content, { jsx: true, loc: true, range: false, comment: false });
  } catch {
    return null;
  }
}

function normalizeBody(node, lines) {
  if (!node.body || !node.body.loc) return [];
  const start = node.body.loc.start.line - 1;
  const end = node.body.loc.end.line;
  return lines
    .slice(start, end)
    .map((l) => l.trim().replace(/\s+/g, " "))
    .filter((l) => l && !l.startsWith("//") && !l.startsWith("*"));
}

function extractFunctions(ast, lines) {
  const functions = [];
  function visit(node) {
    if (!node || typeof node !== "object") return;
    const isFn =
      node.type === "FunctionDeclaration" ||
      node.type === "FunctionExpression" ||
      node.type === "ArrowFunctionExpression";
    if (isFn && node.body && node.body.type === "BlockStatement" && node.loc) {
      const name =
        node.id?.name ||
        (node.parent?.type === "VariableDeclarator" ? node.parent.id?.name : null) ||
        "<anonymous>";
      const bodyLines = normalizeBody(node, lines);
      if (bodyLines.length >= MIN_DUPLICATE_BODY_LINES) {
        functions.push({ name, line: node.loc.start.line, key: bodyLines.join("\n") });
      }
    }
    for (const key of Object.keys(node)) {
      if (key === "parent") continue;
      const child = node[key];
      if (Array.isArray(child)) {
        child.forEach((c) => {
          if (c && typeof c === "object" && c.type) {
            c.parent = node;
            visit(c);
          }
        });
      } else if (child && typeof child === "object" && child.type) {
        child.parent = node;
        visit(child);
      }
    }
  }
  visit(ast);
  return functions;
}

function isErrorInstanceofTest(node) {
  if (!node) return false;
  if (node.type === "UnaryExpression" && node.operator === "!") {
    return isErrorInstanceofTest(node.argument);
  }
  return (
    node.type === "BinaryExpression" &&
    node.operator === "instanceof" &&
    node.right?.type === "Identifier" &&
    node.right.name === "Error"
  );
}

// Names a repo might give its "turn an unknown throw into a message" helper.
const ERROR_HELPER_NAMES = ["describeError", "errorMessage", "formatError", "toErrorMessage"];

let errorHelperCache;

function isCatalogSource(full) {
  if (!/\.(ts|tsx)$/.test(full) || isTestFile(full)) return false;
  const segments = full.split(path.sep);
  return !segments.includes("node_modules") && !segments.includes("__tests__");
}

/**
 * Find this repo's own error-narrowing helper, so the message points somewhere
 * that exists in the workspace being checked rather than naming loregarden's.
 * Returns `{ name, file }`, or null when the repo has no such helper yet — then
 * the advice is to extract one.
 */
function findErrorHelper(sourceRoot, sourceFiles) {
  if (errorHelperCache !== undefined) return errorHelperCache;
  const pattern = new RegExp(`export\\s+(?:async\\s+)?function\\s+(${ERROR_HELPER_NAMES.join("|")})\\b`);
  errorHelperCache = null;
  if (sourceRoot === null) return errorHelperCache;
  for (const full of sourceFiles) {
    let match;
    try {
      match = pattern.exec(fs.readFileSync(full, "utf8"));
    } catch {
      // silent-ok: only the advice's wording depends on this; a finding is reported either way.
      continue;
    }
    if (match) {
      errorHelperCache = { name: match[1], file: path.relative(sourceRoot, full) };
      break;
    }
  }
  return errorHelperCache;
}

/**
 * `err instanceof Error ? err.message : "Failed to …"` — the hand-rolled unknown
 * narrowing, copy-pasted ~45 times in loregarden alone. A shared helper says the
 * same thing, and recovers whatever richer error type the ternary throws away.
 *
 * Only the ternary form. A real type guard inside a helper (`if (!(e instanceof
 * Error)) return …`) is how narrowing is supposed to work and stays legal — which
 * is also why the helper's own file is exempt.
 */
function errorNarrowingErrors(filePath, ast, lines, added, { sourceRoot, sourceFiles }) {
  if (isTestFile(filePath)) return [];
  const helper = findErrorHelper(sourceRoot, sourceFiles);
  if (helper && path.resolve(sourceRoot, helper.file) === path.resolve(filePath)) return [];
  const advice = helper
    ? `use \`${helper.name}(error, "fallback")\` from ${helper.file}`
    : `extract one shared helper (\`describeError(error, fallback)\`) instead of repeating the ternary`;
  const found = [];
  function visit(node) {
    if (!node || typeof node !== "object") return;
    if (node.type === "ConditionalExpression" && isErrorInstanceofTest(node.test) && node.loc) {
      const lineno = node.loc.start.line;
      const text = lines[lineno - 1] ?? "";
      if (added.has(lineno) && !text.includes(ALLOW_INSTANCEOF)) {
        found.push(`${filePath}:${lineno}: inline \`instanceof Error\` ternary; ${advice}`);
      }
    }
    for (const key of Object.keys(node)) {
      if (key === "parent") continue;
      const child = node[key];
      if (Array.isArray(child)) {
        child.forEach((c) => c && typeof c === "object" && c.type && visit(c));
      } else if (child && typeof child === "object" && child.type) {
        visit(child);
      }
    }
  }
  visit(ast);
  return found;
}

/**
 * A file this run was told to grade but could not read or parse — missing (a
 * cone sparse-checkout, a `skip-worktree` entry whose file was removed),
 * unreadable, or unparseable. `existsSync` + `continue` treated every one of
 * those exactly like a file that graded clean: `examined 1 file(s)` +
 * `checks passed.` + exit 0, over a violation sitting in the commit.
 * Mirrors `UnexaminableFileError` in precommit_git_diff.py.
 */
class UnexaminableFileError extends UnexaminableError {}

/** git's C-quoting escapes, as `quote_c_style` writes them. */
const C_ESCAPES = { a: 7, b: 8, f: 12, n: 10, r: 13, t: 9, v: 11, "\\": 92, '"': 34 };

/**
 * A source file larger than this is not graded. Mirrors `MAX_SOURCE_BYTES` in
 * precommit_git_diff.py: no hand-written module comes near it, and a path that
 * does is a device, a stream, or a mistake.
 */
const MAX_SOURCE_BYTES = 8 * 1024 * 1024;

/**
 * The text of a file this gate is about to grade, or a loud failure. Never
 * null: the caller cannot tell "nothing wrong here" from "I never read it",
 * and it took the first reading every time.
 *
 * The same rule as `read_source_text` in precommit_git_diff.py, in the same
 * order: resolve, refuse a non-regular target, refuse a target that leaves the
 * repository, cap the size, then read. A bare `readFileSync` follows a
 * committed `src/x.ts -> /dev/zero` until the host gives out, and reads and
 * reports on a file the repository does not contain — one gate refusing that
 * while its mirror does not is a rule that exists only in one language.
 *
 * The boundary is crossed only when the *listed* path is inside `repoRoot` and
 * its target is not; a path the caller named outright scoped the run itself.
 * Both sides are real-pathed, or a checkout behind a symlinked prefix (macOS
 * `/var` -> `/private/var`) has the check silently skipped for every file.
 */
function readSource(filePath, repoRoot) {
  let real;
  let stat;
  try {
    real = fs.realpathSync(filePath);
    stat = fs.statSync(real);
  } catch (err) {
    throw new UnexaminableFileError(
      `${filePath}: this run could not read it, so it cannot be reported clean (${err.message})`,
    );
  }
  if (!stat.isFile()) {
    throw new UnexaminableFileError(
      `${filePath}: not a regular file (resolves to ${real}), so it cannot be graded and cannot be reported clean`,
    );
  }
  if (repoRoot) {
    const root = fs.realpathSync(repoRoot);
    // The listed path with its *directory* resolved but not the file itself —
    // `locatedPath` in precommit_git_diff.py, and for the same reason.
    const located = path.join(fs.realpathSync(path.dirname(filePath)), path.basename(filePath));
    // Component containment, not `startsWith`: `/w/repo` is a string prefix of
    // `/w/repo-vendor/x.ts`, which is where vendored trees sit.
    const inside = (candidate) => candidate === root || candidate.startsWith(root + path.sep);
    if (inside(located) && !inside(real)) {
      throw new UnexaminableFileError(
        `${filePath}: resolves to ${real}, outside the repository at ${root}, so it cannot be graded and cannot be reported clean`,
      );
    }
  }
  if (stat.size > MAX_SOURCE_BYTES) {
    throw new UnexaminableFileError(
      `${filePath}: ${stat.size} bytes exceeds the ${MAX_SOURCE_BYTES}-byte grading limit (resolves to ${real}), so it cannot be graded and cannot be reported clean`,
    );
  }
  let bytes;
  try {
    bytes = fs.readFileSync(real);
  } catch (err) {
    throw new UnexaminableFileError(
      `${filePath}: this run could not read it, so it cannot be reported clean (${err.message})`,
    );
  }
  try {
    // `readFileSync(..., "utf8")` does not throw on invalid UTF-8 — it
    // substitutes U+FFFD — so the gate parsed mangled text and could report it
    // clean. Python refuses the same file with UnicodeDecodeError; this is that
    // rule, in the half of the mirror that could not express it (594).
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch (err) {
    throw new UnexaminableFileError(
      `${filePath}: is not valid UTF-8 (resolves to ${real}), so it cannot be graded ` +
        `and cannot be reported clean (${err.message})`,
    );
  }
}

/** The AST of a file this gate grades. A file it cannot parse is not a file it cleared. */
function parseGradedFile(filePath, content) {
  const ast = parseFile(filePath, content);
  if (ast === null) {
    throw new UnexaminableFileError(
      `${filePath}: this run could not parse it, so it cannot be reported clean`,
    );
  }
  return ast;
}

/**
 * Git exports these into hooks and everything they spawn, and they **override
 * `cwd`** — a gate invoked with `--repo <workspace>` from a context that has
 * GIT_DIR set reads the *other* repository, finds nothing, and reports a pass.
 * Mirrors `GIT_LOCATION_ENV_VARS` in precommit_git_diff.py.
 */
const GIT_LOCATION_ENV_VARS = [
  "GIT_DIR",
  "GIT_WORK_TREE",
  "GIT_INDEX_FILE",
  "GIT_OBJECT_DIRECTORY",
  "GIT_COMMON_DIR",
  "GIT_NAMESPACE",
  "GIT_PREFIX",
  "GIT_ALTERNATE_OBJECT_DIRECTORIES",
  "GIT_CONFIG_COUNT",
];

/**
 * Ad-hoc config git reads from `GIT_CONFIG_KEY_<n>`/`GIT_CONFIG_VALUE_<n>` pairs,
 * counted by `GIT_CONFIG_COUNT`. One pair setting `core.attributesFile` can mark
 * sources `-diff`, emptying a diff while `--name-only` still lists the file.
 * Mirrors `GIT_CONFIG_ENV_PREFIXES` in precommit_git_diff.py.
 */
const GIT_CONFIG_ENV_PREFIXES = ["GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"];

/** Trunk names tried when `DEFAULT_BASE_REF` names nothing; `origin/HEAD` first. */
const TRUNK_REF_CANDIDATES = ["master", "trunk", "develop"];

/**
 * Whether this run could have a TypeScript file to grade, asked before the
 * resolver answers so the parser can load meanwhile. Only a guess about where
 * to spend the wait, and neither wrong answer changes what is graded: a wrong
 * no loads the parser after the resolver, as before; a wrong yes spends half a
 * second of CPU on a parser nothing uses, which on a busy host is wall time.
 * So a source root counts only beside a `tsconfig.json`: `src/` alone is as
 * likely to be a Python package.
 */
function mayGradeTypeScript(repoRoot, files) {
  if (files.length > 0) return true;
  const root = repoRoot ?? process.cwd();
  return TS_SOURCE_ROOT_CANDIDATES.some(
    (dir) =>
      fs.existsSync(path.join(root, dir)) &&
      fs.existsSync(path.join(root, path.dirname(dir), "tsconfig.json")),
  );
}

function checkFile(filePath, content, lines, { added, netGrowing, sourceRoot, sourceFiles }) {
  const fileErrors = [];
  const lineCount = lines.length;

  if (isGeneratedFile(lines)) {
    // A generated file (e.g. an OpenAPI -> TypeScript types module) grows with
    // the API it mirrors; the size rule would block every API addition with a
    // finding nobody can act on. The other rules still run below.
  } else if (isIndexFile(filePath)) {
    if (lineCount > MAX_INDEX_LINES && netGrowing) {
      fileErrors.push(
        `${filePath}: index file is ${lineCount} lines (max ${MAX_INDEX_LINES}); keep barrel files minimal (re-exports only)`,
      );
    }
  } else {
    const maxLines = isComponentFile(filePath) ? MAX_TSX_FILE_LINES : MAX_FILE_LINES;
    if (lineCount > maxLines && netGrowing) {
      fileErrors.push(
        `${filePath}: file is ${lineCount} lines (max ${maxLines}); split into smaller modules`,
      );
    }
  }

  if (isComponentFile(filePath) && !isTestFile(filePath)) {
    lines.forEach((line, idx) => {
      const lineno = idx + 1;
      if (!added.has(lineno)) return;
      for (const pattern of API_CALL_PATTERNS) {
        if (pattern.test(line)) {
          fileErrors.push(
            `${filePath}:${lineno}: direct API call in component; move to a custom hook (useXxx) or service module`,
          );
          break;
        }
      }
    });
  }

  const ast = parseGradedFile(filePath, content);
  {
    fileErrors.push(...errorNarrowingErrors(filePath, ast, lines, added, { sourceRoot, sourceFiles }));
    const functions = extractFunctions(ast, lines);
    const seen = new Map();
    for (const fn of functions) {
      if (seen.has(fn.key)) {
        const first = seen.get(fn.key);
        fileErrors.push(
          `${filePath}: duplicated function bodies detected (${first.name}@${first.line}, ${fn.name}@${fn.line}); extract shared helper to keep DRY`,
        );
      } else {
        seen.set(fn.key, fn);
      }
    }
  }

  return fileErrors;
}

/**
 * Where this repo keeps its TypeScript. loregarden uses client/src; other
 * workspaces put it at src/ or app/. Detected, not hardcoded, because these
 * checks run against every workspace the control plane drives.
 */
/** Version of the cache payload. Bump when the shape of a cached entry or the
 *  meaning of `fn.key` changes, so an old cache is ignored rather than
 *  misread. */
const CATALOG_CACHE_VERSION = 1;

/** Where the parsed-function cache lives.
 *
 * Deliberately outside the repository. A running orchestrator commits the whole
 * working tree, so a cache file inside it would be swept into an unrelated
 * ticket's commit — the repo has lost work to that before. The source root is
 * hashed into the name so two workspaces, or two worktrees of one workspace,
 * never read each other's catalog.
 */
function catalogCachePath(sourceRoot) {
  const key = crypto.createHash("sha1").update(sourceRoot).digest("hex").slice(0, 16);
  return path.join(os.tmpdir(), `loregarden-ts-org-catalog-${key}.json`);
}

/** The cache from disk, or an empty one. Never throws: a corrupt, unreadable or
 *  absent cache means "parse everything", which is slow and correct. */
function readCatalogCache(cacheFile) {
  try {
    const payload = JSON.parse(fs.readFileSync(cacheFile, "utf8"));
    if (payload.version !== CATALOG_CACHE_VERSION) return {};
    return payload.byHash || {};
  } catch {
    // silent-ok: a missing or damaged cache is not a finding — the run
    // reparses from source, which is the answer the cache was standing in for.
    return {};
  }
}

function writeCatalogCache(cacheFile, byHash) {
  try {
    fs.writeFileSync(
      cacheFile,
      JSON.stringify({ version: CATALOG_CACHE_VERSION, byHash }),
      "utf8",
    );
  } catch (err) {
    // silent-ok: the catalog is already built and the run's findings do not
    // depend on this write; the next run reparses and tries again. Said out
    // loud rather than swallowed, because a cache that never persists shows up
    // only as unexplained slowness.
    console.error(`note: could not write the DRY catalog cache (${cacheFile}): ${err.message}`);
  }
}

/**
 * Functions defined elsewhere in the tree, for the cross-file DRY check.
 *
 * Parsing all of `client/src` cost 3186ms of a 4697ms run — 68% — and it was
 * paid on every invocation, at every stage transition in every workspace (808).
 * Entries are cached per file so a warm run reparses only what changed.
 *
 * **Keyed on content, not mtime or size.** A stale entry here does not fail
 * loudly; it silently weakens DRY detection, which is the failure this repo
 * forbids, and a keyless cache has produced exactly that before. Hashing 650
 * files costs tens of milliseconds against 3186ms of parsing, so correctness
 * is nearly free and mtime granularity stops being a question anyone has to
 * reason about.
 */
function buildCatalog(changedSet, sourceRoot, sourceFiles) {
  const catalog = new Map();
  const clientSrc = sourceRoot;
  if (clientSrc === null || !fs.existsSync(clientSrc)) return catalog;

  const cacheFile = catalogCachePath(clientSrc);
  const cached = readCatalogCache(cacheFile);
  // Only what this run saw, so the cache self-prunes as files are deleted or
  // edited rather than growing without bound.
  const fresh = {};

  function record(full, fns) {
    for (const fn of fns) {
      if (!catalog.has(fn.key)) catalog.set(fn.key, []);
      catalog.get(fn.key).push({ file: full, name: fn.name, line: fn.line });
    }
  }

  for (const full of sourceFiles) {
    if (changedSet.has(full)) continue;
    try {
      const content = fs.readFileSync(full, "utf8");
      const hash = crypto.createHash("sha1").update(content).digest("hex");
      const hit = cached[hash];
      if (hit) {
        fresh[hash] = hit;
        record(full, hit);
        continue;
      }
      const lines = content.split("\n");
      const ast = parseFile(full, content);
      if (!ast) continue;
      const fns = extractFunctions(ast, lines).map((fn) => ({
        key: fn.key,
        name: fn.name,
        line: fn.line,
      }));
      fresh[hash] = fns;
      record(full, fns);
    } catch (err) {
      // Background for the DRY catalog, not a file this run grades, so it
      // cannot make the run report a violation clean. It can still weaken a
      // DRY match, so it is reported rather than dropped.
      console.error(
        `note: catalog skipped an unreadable file, so DRY matches may be incomplete: ${full}: ${err.message}`,
      );
    }
  }
  writeCatalogCache(cacheFile, fresh);
  return catalog;
}

function crossDryErrors(filePath, content, lines, catalogFor) {
  const fileErrors = [];
  const ast = parseGradedFile(filePath, content);
  const functions = extractFunctions(ast, lines);
  // Nothing to look up, so the tree is never walked. The graded file is still
  // parsed above — that is this gate's own work, and a file it cannot parse is
  // a finding, not a reason to skip the check.
  if (functions.length === 0) return fileErrors;
  const catalog = catalogFor();
  for (const fn of functions) {
    const matches = catalog.get(fn.key);
    if (!matches || matches.length === 0) continue;
    const refs = matches
      .slice(0, 3)
      .map((m) => `${path.relative(process.cwd(), m.file)}:${m.name}@${m.line}`)
      .join(", ");
    fileErrors.push(
      `${filePath}:${fn.line}: function \`${fn.name}\` duplicates existing code (${refs}); reuse existing logic to keep DRY`,
    );
  }
  return fileErrors;
}

/**
 * The TypeScript files this gate grades. A `discovered` list came from a diff,
 * so it is confined to the repo's own source root — mirroring the lefthook
 * glob, so the gate does not judge build tooling by rules written for
 * application code. An explicit list was already scoped by its caller, and
 * narrowing it again would silently drop files that caller meant to have
 * graded.
 */
async function run({ files, repoRoot: requestedRoot, diffScope, baseRef, label }) {
  // `repoRoot` below is the one the resolver settled on, not the one this
  // process asked for — those differ whenever `--repo` was omitted (594).
  const {
    files: args,
    touched,
    repoRoot,
    sourceRoot,
    sourceFiles: resolvedSources,
  } = await resolveGateScope({
    label,
    repoRoot: requestedRoot,
    diffScope,
    baseRef,
    files,
    // The resolver runs while this process loads the parser: each takes about
    // half a second, and a run that grades anything needs both, one after the
    // other when the spawn was synchronous.
    preload: () => {
      if (mayGradeTypeScript(requestedRoot, files)) preloadParser();
    },
  });
  // Which of the repo's sources this gate's cross-file rules may read is its
  // own policy, not the resolver's.
  const sourceFiles = resolvedSources.filter(isCatalogSource);
  if (args.length === 0) {
    return 0;
  }

  const changedSet = new Set(args.map((a) => path.resolve(a)));

  // Built on first use, not up front. A graded file with no functions has
  // nothing to look up, and the catalog costs a parse of every other file in
  // the tree — so a type-only or constants-only change used to pay 3186ms for
  // a map it never read (808). Memoised, so several graded files share one.
  let catalog = null;
  const catalogFor = () => {
    if (catalog === null) catalog = buildCatalog(changedSet, sourceRoot, sourceFiles);
    return catalog;
  };

  for (const filePath of args) {
    const content = readSource(filePath, repoRoot);
    const lines = content.split("\n");
    const { added, addedCount, deletedCount } = touched(filePath, lines.length);
    const netGrowing = addedCount > deletedCount;
    errors.push(...checkFile(filePath, content, lines, { added, netGrowing, sourceRoot, sourceFiles }));
    if (!isTestFile(filePath)) {
      errors.push(...crossDryErrors(filePath, content, lines, catalogFor));
    }
  }

  if (errors.length > 0) {
    console.error(`${label}: TypeScript organization check failed:`);
    for (const err of errors) {
      console.error(` - ${err}`);
    }
    return 1;
  }

  console.log(`${label}: TypeScript organization checks passed.`);
  return 0;
}

const invocation = parseArgv(process.argv.slice(2));
runGate(invocation.label, () => run(invocation), EX_UNAVAILABLE);
