/**
 * The one answer to "what does this run examine" for every TypeScript gate.
 *
 * There used to be two. `ts_git_diff.cjs` read `worktree` as `git diff HEAD` —
 * uncommitted changes only — while `precommit_git_diff.resolve_scope` reads the
 * same word as union(uncommitted, branch-since-merge-base). The orchestrator
 * commits the whole working tree at every stage boundary, so at a transition
 * gate the tree is always clean and the JS answer selected nothing: five gates
 * hit `if (args.length === 0) exit(0)`, printed nothing at all, and the
 * dispatcher reported the run passed over code nothing had read
 * (lg-carry-product-3279).
 *
 * So there is no scope algorithm in JavaScript any more. This module is the
 * wrapper `ts_organization_check.cjs` already had around `gate_scope_json.py`
 * -> `precommit_git_diff.resolve_scope`, moved out of that 841-line gate so
 * every gate can reach it. What stays on this side is the part that is
 * genuinely each gate's own: which suffixes it grades, and what it does with
 * the answer. Those are passed *in*.
 */

const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");

/** What a TypeScript gate reads unless it asks for more (CSS, say). */
const TS_SOURCE = /\.(ts|tsx)$/;

/** Where a TypeScript source tree lives, most specific first. The resolver
 *  turns the first one that exists into a path against the repository root. */
const TS_SOURCE_ROOT_CANDIDATES = ["client/src", "src", "app", "frontend/src"];

/** The base a gate falls back to when its caller named none. */
const DEFAULT_BASE_REF = "main";

/**
 * This run could not examine something it was asked to grade.
 *
 * **The invariant of every gate here: a gate may not report success over
 * anything it did not actually read.** Every way of failing it lives under this
 * one type and leaves through one handler, so a new way inherits the behaviour
 * instead of becoming the next silent pass. Mirrors `UnexaminableError` in
 * precommit_git_diff.py.
 */
class UnexaminableError extends Error {}

/**
 * The scope resolver never ran far enough to answer: no Python environment, a
 * missing interpreter, a crash before it printed JSON. That is this machine,
 * not the change, so it leaves as EX_UNAVAILABLE (69), which the orchestration
 * runner sends to a person. Exiting 1 read as a violation and sent the stage's
 * agent after code with none in it (lg-workflow-integrity-2111).
 */
class ScopeResolverUnavailableError extends UnexaminableError {}

/** Where this repo keeps its TypeScript; detected, never assumed. Not scope
 *  policy — the gates that read a root stylesheet or a primitive directory
 *  need it whether or not they consult a diff (AC5). */
function tsSourceRoot(repoRoot) {
  for (const candidate of TS_SOURCE_ROOT_CANDIDATES) {
    const full = path.resolve(repoRoot, candidate);
    if (fs.existsSync(full)) return full;
  }
  return path.resolve(repoRoot);
}

function isTestFile(filePath) {
  return (
    filePath.includes("/__tests__/") ||
    filePath.includes(".test.") ||
    filePath.includes(".spec.")
  );
}

/**
 * Shared argv shape for every gate: `--repo`, `--scope`, `--base`, `--all`,
 * positionals.
 *
 * `repoRoot` is left null when `--repo` was not given, rather than defaulting to
 * `process.cwd()`: the resolver answers with the git-derived root, so the gates
 * and the Python gates agree on what "the repository" is regardless of where
 * the caller stood (594). A gate that needs a concrete path before the resolver
 * has answered coalesces it itself.
 */
function parseArgv(argv, sourcePattern = TS_SOURCE) {
  const files = [];
  let repoArg = null;
  let diffScope = "staged";
  let baseRef = DEFAULT_BASE_REF;
  let scanAll = false;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--repo" && argv[i + 1]) repoArg = argv[(i += 1)];
    else if (argv[i] === "--scope" && argv[i + 1]) diffScope = argv[(i += 1)];
    else if (argv[i] === "--base" && argv[i + 1]) baseRef = argv[(i += 1)];
    else if (argv[i] === "--all") scanAll = true;
    else if (sourcePattern.test(argv[i])) files.push(argv[i]);
  }
  const repoRoot = repoArg ? path.resolve(repoArg) : null;
  const label = diffScope === "staged" && !repoArg ? "pre-commit" : "gate";
  return { files, repoRoot, diffScope, baseRef, label, scanAll, sourcePattern };
}

/** Every line of a file, as a touched-line set. */
function wholeFile(lineCount) {
  const added = new Set();
  for (let i = 1; i <= lineCount; i += 1) added.add(i);
  return { added, addedCount: lineCount, deletedCount: 0 };
}

/** Which suffixes a gate grades, as the resolver's repeatable `--suffix`.
 *  Derived from the gate's own SOURCE pattern so the two cannot drift: handing
 *  one gate the wrong list would make it grade nothing forever, which is this
 *  same defect wearing the fix's own hat (AC4). */
const SUFFIXES_BY_PATTERN = new Map([
  [String(/\.(ts|tsx)$/), [".ts", ".tsx"]],
  [String(/\.tsx?$/), [".ts", ".tsx"]],
  [String(/\.(ts|tsx|css)$/), [".ts", ".tsx", ".css"]],
  [String(/\.(css|tsx)$/), [".tsx", ".css"]],
  [String(/\.css$/), [".css"]],
]);

function suffixesFor(sourcePattern) {
  const known = SUFFIXES_BY_PATTERN.get(String(sourcePattern));
  if (known === undefined) {
    // A new gate with a pattern nothing here recognises would otherwise resolve
    // against the empty suffix list and grade nothing forever, silently.
    throw new UnexaminableError(
      `no suffix list for the source pattern ${sourcePattern} — add it to ` +
        "SUFFIXES_BY_PATTERN in ts_gate_scope.cjs, or this gate grades nothing",
    );
  }
  return known;
}

/**
 * `spawn`'s answer — `{ error, status, stdout, stderr }` — without blocking, so
 * the caller can do its own work while the child runs.
 */
function runResolver(command, args) {
  return new Promise((resolve) => {
    const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] });
    const stdout = [];
    const stderr = [];
    child.stdout.setEncoding("utf8").on("data", (chunk) => stdout.push(chunk));
    child.stderr.setEncoding("utf8").on("data", (chunk) => stderr.push(chunk));
    // A child that could not start emits `error`, and may or may not emit
    // `close` after it; the first answer is the one that counts.
    child.on("error", (error) =>
      resolve({ error, status: null, stdout: stdout.join(""), stderr: stderr.join("") }),
    );
    child.on("close", (status) =>
      resolve({ error: null, status, stdout: stdout.join(""), stderr: stderr.join("") }),
    );
  });
}

/** The resolver's own `examined N file(s) — …` notice. Reprinted verbatim on a
 *  diff-scoped run; replaced on an `--all` run, which grades a different list
 *  than the one the resolver counted. */
const EXAMINED_NOTICE = /examined\s+\d+\s+file/i;

/**
 * Ask `gate_scope_json.py` what this run should examine.
 *
 * Run through `server_python.sh` rather than a bare `python3`: the gate scripts
 * need 3.11 and refuse (exit 69) on anything older rather than grading (657).
 *
 * `touched(filePath, lineCount)` answers with the **resolved** scope's
 * `additions`. A gate reaching for a fresh `git diff … HEAD` instead would
 * select the right files and then get an empty added set for every one of them,
 * filter every finding out, and print a credible file count over a pass — which
 * is this bug reproduced behind the fix (AC3).
 */
async function resolveGateScope({
  label,
  repoRoot,
  diffScope,
  baseRef,
  files,
  sourcePattern = TS_SOURCE,
  scanAll = false,
  preload = null,
}) {
  const scriptDir = __dirname;
  const pending = runResolver("bash", [
    path.join(scriptDir, "server_python.sh"),
    path.join(scriptDir, "gate_scope_json.py"),
    "--emit-scope-json",
    ...(repoRoot === null ? [] : ["--repo", repoRoot]),
    "--scope",
    diffScope,
    "--base",
    baseRef,
    "--label",
    label,
    ...suffixesFor(sourcePattern).flatMap((suffix) => ["--suffix", suffix]),
    // The candidate list is the gate's policy; resolving it is not. Passing
    // names rather than an absolute path removes the chicken-and-egg where the
    // source root had to be computed from a repository root only the resolver
    // knows (594).
    ...TS_SOURCE_ROOT_CANDIDATES.flatMap((dir) => ["--select-root-candidate", dir]),
    ...files.map((f) => path.resolve(f)),
  ]);
  if (preload !== null) preload();
  const emitted = await pending;

  if (emitted.error) {
    throw new ScopeResolverUnavailableError(
      `could not run the scope resolver: ${emitted.error.message}`,
    );
  }
  let payload;
  try {
    payload = JSON.parse(emitted.stdout);
  } catch {
    // Anything that is not JSON means the resolver did not get far enough to
    // answer — a missing interpreter, an import failure, a crash. None of those
    // are "nothing to examine", so none of them may become a pass.
    throw new ScopeResolverUnavailableError(
      `the scope resolver produced no usable answer (exit ${emitted.status}): ` +
        `${(emitted.stderr || emitted.stdout || "").trim().split("\n").slice(-3).join(" ")}`,
    );
  }
  if (payload.error) {
    // The notices carry the deletion skip and any submodule announcement; they
    // explain the refusal below, so they are printed before it.
    for (const notice of payload.notices || []) console.log(notice);
    throw new UnexaminableError(payload.error);
  }

  // Everything below measures against the root the resolver used, not the one
  // this process guessed.
  const resolvedRoot = payload.repo_root ?? repoRoot ?? null;
  // No repository at all — a bare file list outside one. Python skips the
  // containment check in exactly that case, so relpaths become absolute rather
  // than this process crashing on `path.relative(null, ...)`, which would fail
  // the run for a reason unrelated to what it examined.
  const relOf = (filePath) =>
    resolvedRoot === null
      ? path.resolve(filePath)
      : path.relative(resolvedRoot, path.resolve(filePath));
  const untracked = new Set(payload.untracked || []);
  const undiffable = new Set(payload.undiffable || []);
  const additions = payload.additions || {};
  const counts = payload.counts || {};
  const sourceFiles = payload.source_files ?? [];

  const diffTouched = (filePath, lineCount) => {
    const rel = relOf(filePath);
    // Untracked, or changed in a way git would not describe: there is no
    // smaller honest answer than the whole file, and the empty set is what let
    // `-diff` pass everything.
    if (untracked.has(rel) || undiffable.has(rel)) return wholeFile(lineCount);
    const [addedCount = 0, deletedCount = 0] = counts[rel] || [];
    return { added: new Set(additions[rel] || []), addedCount, deletedCount };
  };

  // `--all` is caller-side policy over the payload, which is why the Python
  // resolver needs no `--all` of its own: it already carries `source_files`.
  // `added: null` means "every line counts" to `spanTouched`, so an audit run
  // reports findings on lines no diff touched (AC6). A caller that also named
  // explicit files scoped the run on purpose (the resolver already narrowed
  // `payload.files` to them) — `--all` on top of that widens the touched-line
  // set, not the file list, or an audit of three named files silently grades
  // the other 1,487 and fails on their standing violations instead.
  const graded = scanAll ? (files.length > 0 ? payload.files : [...sourceFiles]) : payload.files;
  const touched = scanAll
    ? () => ({ added: null, addedCount: 0, deletedCount: 0 })
    : diffTouched;

  for (const notice of payload.notices || []) {
    if (scanAll && EXAMINED_NOTICE.test(notice)) continue;
    console.log(notice);
  }
  if (scanAll) {
    // The count has to describe what was graded. Printing the diff-scope count
    // over an audit of the whole tree is the same lie the examined line exists
    // to end: "graded the tree" and "graded the diff" must read differently.
    const where = payload.select_root ?? resolvedRoot ?? ".";
    console.log(
      `${label}: examined ${graded.length} file(s) — every source file under ` +
        `${resolvedRoot === null ? where : path.relative(resolvedRoot, where) || "."} (--all)`,
    );
  }

  return {
    scope: payload.scope,
    files: graded,
    touched,
    repoRoot: resolvedRoot,
    sourceRoot: payload.select_root ?? null,
    sourceFiles,
  };
}

/**
 * Run a gate's body and turn what it threw into the right exit code.
 *
 * One handler for the one invariant: a scope this run could not resolve, and a
 * file it could not read, are both things it did not examine. A resolver this
 * machine could not run is 69 (a person); anything else is 1 (the change).
 */
function runGate(label, body, exUnavailable) {
  body().then(
    (code) => process.exit(code),
    (err) => {
      if (!(err instanceof UnexaminableError)) {
        // What an uncaught throw did before the gate was async: the stack, exit 1.
        console.error(err);
        process.exit(1);
      }
      console.error(`${label}: cannot determine what to examine: ${err.message}`);
      process.exit(err instanceof ScopeResolverUnavailableError ? exUnavailable : 1);
    },
  );
}

module.exports = {
  TS_SOURCE,
  TS_SOURCE_ROOT_CANDIDATES,
  DEFAULT_BASE_REF,
  UnexaminableError,
  ScopeResolverUnavailableError,
  tsSourceRoot,
  isTestFile,
  parseArgv,
  wholeFile,
  resolveGateScope,
  runGate,
};
