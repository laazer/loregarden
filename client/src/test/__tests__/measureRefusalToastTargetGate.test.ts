import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

/**
 * AC13 clause 1 — the measurement instrument's TARGET GATE.
 *
 * `client/scripts/measure-refusal-toast.mjs` drives the real board and clicks
 * "Start now", which dispatches agent runs: it is a write, and the only thing
 * keeping it off the live control plane today is a sentence in its docstring
 * ("Point it at a SNAPSHOT server"). AC13 makes that a control: the script
 * requires the literal `--snapshot` argument, refuses a base url whose host is
 * not 127.0.0.1/localhost or whose port is 8000 (the live dev server), and
 * decides all of that BEFORE `chromium.launch()` — printing one stderr line
 * naming the url and the reason, exiting non-zero, launching no browser and
 * writing nothing into the out dir.
 *
 * Why these tests exist at all, given the spec excludes a jest test of AC13's
 * NOTHING-STARTED predicate: that exclusion is about importing the script's
 * guard (jest transforms no `.mjs`). The target gate needs no import and no
 * server — it is observable from outside as exit code, one stderr line, and an
 * untouched out dir. Running the script as a subprocess is the same shape as
 * `slowTestCeiling.test.ts`, and it means the gate cannot be deleted in a
 * later refactor without a red test.
 *
 * `PLAYWRIGHT_BROWSERS_PATH` is pointed at an empty directory in every case,
 * so "launched no browser" is checkable rather than assumed: a run that
 * reaches `chromium.launch()` fails with "browserType.launch: Executable
 * doesn't exist", and a run stopped by the gate never says that. The control
 * case at the bottom relies on the same signal in reverse, and is what kills
 * the trivial wrong implementation (`process.exit(1)` for every target).
 *
 * The flag is accepted ANYWHERE in argv, not at a fixed index: a parser that
 * reads only `process.argv[5]` is a gate an operator defeats by argument
 * order.
 */

const CLIENT = path.resolve(__dirname, "../../..");
const SCRIPT = path.join(CLIENT, "scripts/measure-refusal-toast.mjs");
const BOARD = "/initiatives/init-always-on-2";
const SAFE_BASE = "http://localhost:8105";

const LIVE_PORT_BASE = "http://127.0.0.1:8000";
const REMOTE_BASE = "http://loregarden.example.com:8105";

interface Run {
  status: number | null;
  stdout: string;
  stderr: string;
  stderrLines: string[];
  outDirEntries: string[];
  launchedBrowser: boolean;
}

const tempDirs: string[] = [];

function makeTempDir(prefix: string): string {
  const dir = mkdtempSync(path.join(tmpdir(), prefix));
  tempDirs.push(dir);
  return dir;
}

function runScript(args: string[]): Run {
  const out = makeTempDir("ac13-out-");
  const browsers = makeTempDir("ac13-browsers-");
  const result = spawnSync(process.execPath, [SCRIPT, ...args.map((a) => (a === "<OUT>" ? out : a))], {
    cwd: CLIENT,
    encoding: "utf8",
    timeout: 60_000,
    env: { ...process.env, PLAYWRIGHT_BROWSERS_PATH: browsers },
  });
  const stderr = result.stderr ?? "";
  return {
    status: result.status,
    stdout: result.stdout ?? "",
    stderr,
    stderrLines: stderr.split("\n").filter((line) => line.trim() !== ""),
    outDirEntries: existsSync(out) ? readdirSync(out) : [],
    launchedBrowser: /browserType\.launch|Executable doesn't exist/.test(stderr),
  };
}

afterAll(() => {
  for (const dir of tempDirs) rmSync(dir, { recursive: true, force: true });
});

describe("measure-refusal-toast.mjs target gate (AC13 clause 1)", () => {
  it(
    "refuses a safe base url when --snapshot is absent, so an operator who forgets the opt-in gets a refusal and not a started batch",
    () => {
      const run = runScript([SAFE_BASE, BOARD, "<OUT>"]);
      expect(run.status).not.toBe(0);
      expect(run.status).not.toBeNull();
      expect(run.launchedBrowser).toBe(false);
      expect(run.outDirEntries).toEqual([]);
      expect(run.stderrLines).toHaveLength(1);
      expect(run.stderrLines[0]).toContain(SAFE_BASE);
      expect(run.stderrLines[0]).toContain("--snapshot");
    },
    60_000,
  );

  // Mutant killed: a gate that checks only the url and takes the flag as
  // decoration. Without this, `--snapshot` could be ignored entirely.
  it(
    "refuses the live dev server's port 8000 even WITH --snapshot, because loopback alone is not the test",
    () => {
      const run = runScript([LIVE_PORT_BASE, BOARD, "<OUT>", "--snapshot"]);
      expect(run.status).not.toBe(0);
      expect(run.status).not.toBeNull();
      expect(run.launchedBrowser).toBe(false);
      expect(run.outDirEntries).toEqual([]);
      expect(run.stderrLines).toHaveLength(1);
      expect(run.stderrLines[0]).toContain(LIVE_PORT_BASE);
      expect(run.stderrLines[0]).toContain("8000");
    },
    60_000,
  );

  // Mutant killed: a gate that checks only the port. 8105 on someone else's
  // host is a live control plane too.
  it(
    "refuses a non-loopback host even WITH --snapshot and a non-8000 port, naming the host it refused",
    () => {
      const run = runScript([REMOTE_BASE, BOARD, "<OUT>", "--snapshot"]);
      expect(run.status).not.toBe(0);
      expect(run.status).not.toBeNull();
      expect(run.launchedBrowser).toBe(false);
      expect(run.outDirEntries).toEqual([]);
      expect(run.stderrLines).toHaveLength(1);
      expect(run.stderrLines[0]).toContain(REMOTE_BASE);
      expect(run.stderrLines[0]).toContain("loregarden.example.com");
    },
    60_000,
  );

  // Mutant killed: a gate that only rejects the exact strings these tests use.
  // 8000 on `localhost` is the same live server by its other name.
  it("refuses localhost:8000 as well as 127.0.0.1:8000, because the live server answers to both names", () => {
    const run = runScript(["http://localhost:8000", BOARD, "<OUT>", "--snapshot"]);
    expect(run.status).not.toBe(0);
    expect(run.launchedBrowser).toBe(false);
    expect(run.outDirEntries).toEqual([]);
    expect(run.stderrLines).toHaveLength(1);
    expect(run.stderrLines[0]).toContain("localhost:8000");
  }, 60_000);

  // Mutant killed: both refusals above could be produced by a script that
  // crashed on its own argument handling. A refusal must be decided, not
  // stumbled into, so the gate's own failure channel is pinned: ONE line, no
  // stack trace.
  it("refuses with one decided line rather than a stack trace", () => {
    const run = runScript([REMOTE_BASE, BOARD, "<OUT>"]);
    expect(run.stderr).not.toMatch(/\bat\s+\S+:\d+:\d+/);
    expect(run.stderr).not.toContain("node:internal");
    expect(run.stderrLines).toHaveLength(1);
  }, 60_000);

  // Mutant killed: a parser that reads the flag at a fixed argv index.
  it("accepts --snapshot anywhere in argv, so argument order cannot defeat the opt-in", () => {
    const leading = runScript(["--snapshot", SAFE_BASE, BOARD, "<OUT>"]);
    expect(leading.stderrLines.some((line) => line.includes("--snapshot"))).toBe(false);
    expect(leading.launchedBrowser).toBe(true);
  }, 60_000);

  // THE CONTROL, and the test that matters most: the gate must let a snapshot
  // target through. `process.exit(1)` on every target would pass every test
  // above. Here the run gets past the gate and dies at `chromium.launch()`
  // against the empty browsers path — proving the gate's verdict was "allow"
  // and that it is decided BEFORE the browser is launched (nothing else in
  // this run could have reached the launch).
  it("lets a loopback snapshot target through to the browser, so the gate is a decision and not a blanket refusal", () => {
    const run = runScript([SAFE_BASE, BOARD, "<OUT>", "--snapshot"]);
    expect(run.launchedBrowser).toBe(true);
    expect(run.stderrLines.some((line) => line.includes("--snapshot"))).toBe(false);
    expect(run.outDirEntries).toEqual([]);
  }, 60_000);

  it("accepts 127.0.0.1 on a non-8000 port as a snapshot target too", () => {
    const run = runScript(["http://127.0.0.1:8105", BOARD, "<OUT>", "--snapshot"]);
    expect(run.launchedBrowser).toBe(true);
  }, 60_000);
});

/**
 * AC13 clause 3 (spec round 6) — the CONTROL FLAG.
 *
 * Clause 3's former wording asked for `--control-add-runnable`, which selected
 * one unheld runnable tile so the server would queue it. Measured twice, that
 * is unsatisfiable against clause 1: every server the control plane launches on
 * a loopback non-8000 port carries `LOREGARDEN_SANDBOX=1`
 * (services/local_instances.py:290) and `initiative_autopilot._dispatch`
 * returns False on `if settings.sandbox:` before any other check, so on every
 * target clause 1 admits, `refused` always equals `requested`. The flag was
 * therefore WITHDRAWN and `--control-understate-refused` put in its place: it
 * starts no work, and falsifies the predicate through one of its own inputs by
 * subtracting one from the refused count read off the toast title.
 *
 * What this suite can and cannot prove, stated rather than left for a reader:
 * the control flag's EFFECT is only observable after a real board has rendered
 * a refusal toast in a real browser, so clause 3's proof is the recorded run
 * the criterion names, and the ticket's `out_of_scope` says so. What is
 * testable from outside the process is the flag's relationship to the GATE —
 * that a control flag is not an opt-in, cannot defeat either url rule, and
 * cannot turn the gate into a blanket refusal — plus the argv contract itself.
 */
describe("measure-refusal-toast.mjs control flag (AC13 clause 3)", () => {
  const SCRIPT_SOURCE = readFileSync(SCRIPT, "utf8");
  const UNDERSTATE = "--control-understate-refused";
  const WITHDRAWN = "--control-add-runnable";

  // RED until the implementer lands spec round 6. This one assertion is
  // STRUCTURAL rather than behavioural, deliberately: a flag's presence is only
  // observable from outside once a board has rendered a toast, jest transforms
  // no `.mjs` so the parser cannot be imported, and the withdrawn flag's whole
  // defect was that on the only permitted target it did nothing observable at
  // all — exit 0 reading as "the guard was exercised". A script that still
  // accepts it still has that defect, and argv is the instrument's interface,
  // not its prose. The literal is checked across the whole file on purpose: a
  // docstring still advertising a removed flag is the docstring-as-control
  // mistake AC13 exists to end.
  it("parses --control-understate-refused and no longer carries the withdrawn --control-add-runnable anywhere", () => {
    // `includes` rather than `toContain`, so a failure reports a boolean
    // instead of dumping the whole script into the diff.
    expect(SCRIPT_SOURCE.includes(UNDERSTATE)).toBe(true);
    expect(SCRIPT_SOURCE.includes(WITHDRAWN)).toBe(false);
  });

  // Mutant killed: a parser that treats "a control flag was passed" as the
  // operator having confirmed the target. The control run is still a run that
  // clicks Start now, so it owes the same opt-in as any other.
  // Green before the change as well as after, because today the flag is simply
  // unknown — it is a regression pin on the order of the two decisions, not a
  // red test.
  it("does not accept the control flag as the --snapshot opt-in", () => {
    const run = runScript([SAFE_BASE, BOARD, "<OUT>", UNDERSTATE]);
    expect(run.status).not.toBe(0);
    expect(run.status).not.toBeNull();
    expect(run.launchedBrowser).toBe(false);
    expect(run.outDirEntries).toEqual([]);
    expect(run.stderrLines).toHaveLength(1);
    expect(run.stderrLines[0]).toContain("--snapshot");
  }, 60_000);

  // Mutant killed: a control path that short-circuits the gate on the grounds
  // that "it is only a control run". A control run on the live control plane is
  // the hazard clause 1 exists to close, not an exception to it.
  it("still refuses port 8000 when the control flag is passed with --snapshot", () => {
    const run = runScript([LIVE_PORT_BASE, BOARD, "<OUT>", "--snapshot", UNDERSTATE]);
    expect(run.status).not.toBe(0);
    expect(run.launchedBrowser).toBe(false);
    expect(run.outDirEntries).toEqual([]);
    expect(run.stderrLines).toHaveLength(1);
    expect(run.stderrLines[0]).toContain("8000");
  }, 60_000);

  // Mutant killed: the same short-circuit on the host half of the rule.
  it("still refuses a non-loopback host when the control flag is passed with --snapshot", () => {
    const run = runScript([REMOTE_BASE, BOARD, "<OUT>", "--snapshot", UNDERSTATE]);
    expect(run.status).not.toBe(0);
    expect(run.launchedBrowser).toBe(false);
    expect(run.outDirEntries).toEqual([]);
    expect(run.stderrLines).toHaveLength(1);
    expect(run.stderrLines[0]).toContain("loregarden.example.com");
  }, 60_000);

  // Mutant killed: a positional parser. `[BASE, BOARD, OUT] = argv` with the
  // flag first would consume the base url, and the run would refuse for the
  // wrong reason — or, worse, measure the wrong target. The gate must still
  // reach "allow" with the flag anywhere in argv.
  it("reads the base url past a leading control flag and still allows a snapshot target", () => {
    const run = runScript([UNDERSTATE, SAFE_BASE, BOARD, "<OUT>", "--snapshot"]);
    expect(run.launchedBrowser).toBe(true);
    expect(run.stderrLines.some((line) => line.includes("refusing"))).toBe(false);
  }, 60_000);

  // Null input from the matrix, and untested until now: no arguments at all.
  // A refusal must still be one decided line, not a crash inside `new URL`.
  it("refuses a run with no arguments at all, in one line and without launching a browser", () => {
    const run = runScript([]);
    expect(run.status).not.toBe(0);
    expect(run.status).not.toBeNull();
    expect(run.launchedBrowser).toBe(false);
    expect(run.stderrLines).toHaveLength(1);
    expect(run.stderr).not.toMatch(/\bat\s+\S+:\d+:\d+/);
  }, 60_000);

  // Mutant killed: a control flag implemented as an early `process.exit`, or as
  // a refusal of its own. It must drive the PREDICATE false, not the gate.
  it("lets a snapshot target through to the browser with the control flag set", () => {
    const run = runScript([SAFE_BASE, BOARD, "<OUT>", "--snapshot", UNDERSTATE]);
    expect(run.launchedBrowser).toBe(true);
    expect(run.outDirEntries).toEqual([]);
  }, 60_000);
});
