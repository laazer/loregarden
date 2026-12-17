// @registry-check: runs on pre-commit (.lefthook/scripts/registry-checks.sh)
/**
 * No client test waits on real time — checked against the test tree itself.
 *
 * The client half of `server/tests/test_suite_clock_hermeticity.py`
 * (lg-build-verification-3408). A test that sleeps, or waits out a component's
 * real poll interval, measures the machine as much as the code: it spends the
 * wait on every run, and under load it overshoots an exact call count or
 * undershoots a `waitFor` budget. The census found twelve, among them a 50ms
 * wait "proving" a 5s poll had stopped, and a 1.2s wait that could not see the
 * 5s refetch it was there to rule out. Both passed against a mutant that kept
 * polling.
 *
 * Refused, in a test file or test helper, outside jest fake timers:
 *   - `setTimeout` / `setInterval` with a delay that is not a literal 0 (a
 *     zero-delay `setTimeout` is a macrotask turn, not a wait);
 *   - a `waitFor` or `findBy*` timeout above Testing Library's 1000ms default,
 *     which is waiting for a real timer in the code under test to fire.
 *
 * Fake timers cover a call when `jest.useFakeTimers()` runs before it in the
 * same test, or in a `beforeEach`/`beforeAll` of an enclosing `describe` or of
 * the file. A wait that must stay real goes in ALLOWED with its reason.
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import ts from "typescript";

const SRC = join(__dirname, "..", "..");

/** Testing Library's own `waitFor` / `findBy*` timeout. */
const DEFAULT_WAIT_MS = 1000;

/**
 * Real-time waits that stay, with the reason each must. Keyed by the path
 * under `src/` and the call's text with its whitespace collapsed.
 */
const ALLOWED: Record<string, string> = {
  'components/studio/__tests__/TicketStudioCapCommit.test.tsx :: waitFor(() => screen.getByRole("button", { name: /create .* items across/i }), { timeout: 10_000, })':
    "A bound on a condition, not a wait for a timer: the fixture's sessions are idle, so the " +
    "panel polls nothing, and the button appears once the lazy studio panel has rendered " +
    "(the whole file runs in about 1.3s). The budget covers that cold render on a loaded runner.",
  'components/studio/__tests__/TicketStudioFinalization.test.tsx :: waitFor(() => screen.getByRole("button", { name: /create .* items across/i }), { timeout: 10_000, })':
    "The same helper and the same idle fixture as TicketStudioCapCommit: a bound on a cold " +
    "render, which nothing in the panel times.",
};

const TEST_FILE = /\.(test|spec)\.tsx?$/;
const TEST_HELPER_DIR = /(^|\/)test\//;

function testFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) return entry === "node_modules" ? [] : testFiles(path);
    const relative = path.slice(SRC.length + 1);
    const isTs = /\.tsx?$/.test(entry) && !entry.endsWith(".d.ts");
    return isTs && (TEST_FILE.test(entry) || TEST_HELPER_DIR.test(relative)) ? [relative] : [];
  });
}

export interface RealTimeWait {
  call: string;
  shape: "timer delay" | "wait timeout";
}

const collapse = (text: string) => text.replace(/\s+/g, " ").trim();

function calleeName(call: ts.CallExpression): string {
  const callee = call.expression;
  if (ts.isIdentifier(callee)) return callee.text;
  if (ts.isPropertyAccessExpression(callee)) return callee.name.text;
  return "";
}

function isFakeTimersCall(node: ts.Node): boolean {
  return (
    ts.isCallExpression(node) &&
    ts.isPropertyAccessExpression(node.expression) &&
    node.expression.name.text === "useFakeTimers"
  );
}

function containsBefore(root: ts.Node, before: number, test: (node: ts.Node) => boolean): boolean {
  let found = false;
  const visit = (node: ts.Node) => {
    if (found || node.getStart() >= before) return;
    if (test(node)) found = true;
    else ts.forEachChild(node, visit);
  };
  ts.forEachChild(root, visit);
  return found;
}

/** The callback a `describe` / `it` / `beforeEach`… call was given, if it is one. */
function blockCallback(call: ts.CallExpression): ts.FunctionLikeDeclaration | undefined {
  const callback = call.arguments.find((arg) => ts.isArrowFunction(arg) || ts.isFunctionExpression(arg));
  return callback as ts.FunctionLikeDeclaration | undefined;
}

const SETUP = new Set(["beforeEach", "beforeAll"]);
const TESTS = new Set(["it", "test"]);
const SUITE = new Set(["describe"]);

/** A `beforeEach` / `beforeAll` among `scope`'s own statements that fakes timers. */
function setupFakesTimers(statements: readonly ts.Statement[]): boolean {
  return statements.some((statement) => {
    if (isFakeTimersCall(statement) || (ts.isExpressionStatement(statement) && isFakeTimersCall(statement.expression)))
      return true;
    if (!ts.isExpressionStatement(statement) || !ts.isCallExpression(statement.expression)) return false;
    const call = statement.expression;
    const callback = blockCallback(call);
    return SETUP.has(calleeName(call)) && callback !== undefined && containsBefore(callback, Infinity, isFakeTimersCall);
  });
}

function bodyStatements(fn: ts.FunctionLikeDeclaration): readonly ts.Statement[] {
  return fn.body && ts.isBlock(fn.body) ? fn.body.statements : [];
}

/** Whether jest fake timers are installed wherever `node` runs. */
function underFakeTimers(node: ts.Node, file: ts.SourceFile): boolean {
  if (setupFakesTimers(file.statements)) return true;
  for (let parent = node.parent; parent; parent = parent.parent) {
    if (!(ts.isArrowFunction(parent) || ts.isFunctionExpression(parent))) continue;
    const owner = parent.parent;
    if (!ts.isCallExpression(owner)) continue;
    const name = calleeName(owner);
    if (TESTS.has(name) && containsBefore(parent, node.getStart(), isFakeTimersCall)) return true;
    if (SUITE.has(name) && setupFakesTimers(bodyStatements(parent))) return true;
  }
  return false;
}

function literalMs(node: ts.Expression | undefined): number | undefined {
  if (node && ts.isNumericLiteral(node)) return Number(node.text.replace(/_/g, ""));
  return undefined;
}

function timeoutOption(options: ts.Expression | undefined): number | undefined {
  if (!options || !ts.isObjectLiteralExpression(options)) return undefined;
  for (const property of options.properties) {
    if (ts.isPropertyAssignment(property) && property.name.getText() === "timeout") {
      return literalMs(property.initializer) ?? Number.POSITIVE_INFINITY;
    }
  }
  return undefined;
}

function waitIn(call: ts.CallExpression): RealTimeWait["shape"] | undefined {
  const name = calleeName(call);
  const callee = call.expression.getText();
  if ((name === "setTimeout" || name === "setInterval") && !callee.startsWith("jest.")) {
    const delay = call.arguments[1];
    return delay === undefined || literalMs(delay) === 0 ? undefined : "timer delay";
  }
  const options = name === "waitFor" ? call.arguments[1] : /^find(All)?By/.test(name) ? call.arguments[2] : undefined;
  const timeout = timeoutOption(options);
  return timeout !== undefined && timeout > DEFAULT_WAIT_MS ? "wait timeout" : undefined;
}

/** Every real-time wait in `source`. Exported for the controls below. */
export function realTimeWaits(source: string, fileName = "probe.test.tsx"): RealTimeWait[] {
  const file = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found: RealTimeWait[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isCallExpression(node)) {
      const shape = waitIn(node);
      if (shape && !underFakeTimers(node, file)) found.push({ call: collapse(node.getText(file)), shape });
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return found;
}

function flagged(): string[] {
  return testFiles(SRC)
    .filter((path) => path !== "components/__tests__/testsWaitOnNoRealTime.test.ts")
    .flatMap((path) => {
      const source = readFileSync(join(SRC, path), "utf8");
      if (!/setTimeout|setInterval|timeout/.test(source)) return [];
      return realTimeWaits(source, path).map(({ call }) => `${path} :: ${call}`);
    });
}

describe("client tests wait on no real time", () => {
  const found = flagged();

  it("refuses every real-time wait not named in ALLOWED", () => {
    const unreviewed = found.filter((key) => !(key in ALLOWED));
    if (unreviewed.length > 0) {
      throw new Error(
        "These tests wait on real time, so they spend the wait on every run and race the " +
          "machine under load:\n  " +
          unreviewed.join("\n  ") +
          "\n\nCall jest.useFakeTimers() before rendering and step the clock with " +
          "`await act(() => jest.advanceTimersByTimeAsync(ms))`; hold a promise open the test " +
          "resolves instead of resolving it on a timer; flush pending work with one " +
          "`setTimeout(resolve, 0)` turn rather than a delay. If a wait must stay real, add it " +
          "to ALLOWED in testsWaitOnNoRealTime.test.ts with the reason.",
      );
    }
  });

  it("has no stale ALLOWED entry", () => {
    // A waiver that matches nothing is fiction; delete it with its wait.
    expect(Object.keys(ALLOWED).filter((key) => !found.includes(key))).toEqual([]);
  });

  it("finds the shapes it was built from", () => {
    // A control: a scan that quietly matched nothing would pass the test above.
    const source = `
      it("x", async () => {
        await new Promise((resolve) => setTimeout(resolve, 1200));
        await waitFor(() => expect(api.runLog).toHaveBeenCalledTimes(2), { timeout: 4000 });
        await screen.findByText(/logged in/, {}, { timeout: 4000 });
        setInterval(poll, POLL_MS);
      });`;
    expect(realTimeWaits(source).map((wait) => wait.shape)).toEqual([
      "timer delay",
      "wait timeout",
      "wait timeout",
      "timer delay",
    ]);
  });

  it("passes a macrotask turn, a default wait, and anything under fake timers", () => {
    const source = `
      it("turn", async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
        await waitFor(() => expect(x).toBe(1));
        await waitFor(() => expect(x).toBe(1), { timeout: 1000 });
      });
      it("faked in the test", async () => {
        jest.useFakeTimers();
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      describe("faked for the suite", () => {
        beforeEach(() => jest.useFakeTimers({ advanceTimers: true }));
        it("y", async () => {
          await waitFor(() => expect(x).toBe(1), { timeout: 4000 });
        });
      });`;
    expect(realTimeWaits(source)).toEqual([]);
  });

  it("does not let a fake clock installed later in a test cover a wait before it", () => {
    const source = `
      it("z", async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
        jest.useFakeTimers();
      });`;
    expect(realTimeWaits(source)).toHaveLength(1);
  });
});
