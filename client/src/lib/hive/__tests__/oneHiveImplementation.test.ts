// @registry-check: scans the source tree, like components/__tests__/dialogsTrapFocus.test.ts
/**
 * There is one Hive implementation, and nothing is left stranded.
 *
 * `lg-hive-workplace-900`, requirements **R5-b**, **R28-a**, **R29-b**. A
 * per-component test would not notice a second world-model path surviving in a
 * file nobody opened, so the fixture is the repository: find what builds a Hive
 * world and require there to be one of them, fed from runs.
 *
 * Written before the removals happen.
 */

import { readdirSync, readFileSync, existsSync, statSync } from "node:fs";
import { join } from "node:path";

const SRC = join(__dirname, "..", "..", "..");

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      return entry === "__tests__" || entry === "node_modules" ? [] : sourceFiles(path);
    }
    return /\.tsx?$/.test(path) ? [path] : [];
  });
}

const FILES = sourceFiles(SRC).map((path) => ({
  path: path.slice(SRC.length + 1),
  source: readFileSync(path, "utf8"),
}));

describe("the world model is built from runs, in one place (R5-b)", () => {
  it("finds the source tree at all", () => {
    // A scan that quietly matched nothing passes every assertion below.
    expect(FILES.length).toBeGreaterThan(200);
    expect(FILES.map((f) => f.path)).toContain(join("lib", "hive", "worldModel.ts"));
  });

  it("is called from exactly one component module", () => {
    const callers = FILES.filter(
      (file) => file.path.startsWith("components") && file.source.includes("buildHiveWorld("),
    );

    expect(callers.map((file) => file.path)).toHaveLength(1);
  });

  it("is never handed a WorkflowStageView", () => {
    const offenders = FILES.filter(
      (file) =>
        file.source.includes("buildHiveWorld(") && /WorkflowStageView/.test(file.source),
    );

    expect(offenders.map((file) => file.path)).toEqual([]);
  });

  it("declares no stage-shaped overload or adapter in the world model", () => {
    const worldModel = FILES.find((f) => f.path === join("lib", "hive", "worldModel.ts"))!;

    expect(worldModel.source).not.toContain("WorkflowStageView");
    expect(worldModel.source).not.toContain("stageStatusMeta");
  });
});

describe("the per-ticket Hive panel is gone (R28-a)", () => {
  it("HiveSimulationPanel.tsx does not exist", () => {
    expect(existsSync(join(SRC, "components", "dashboard", "HiveSimulationPanel.tsx")))
      .toBe(false);
  });

  it("its stylesheet does not exist", () => {
    expect(existsSync(join(SRC, "components", "dashboard", "HiveSimulationPanel.css")))
      .toBe(false);
  });

  it("nothing imports it", () => {
    const importers = FILES.filter((file) => file.source.includes("HiveSimulationPanel"));

    expect(importers.map((file) => file.path)).toEqual([]);
  });

  it("the excluded-panels registry no longer names it", () => {
    const registry = readFileSync(
      join(SRC, "components", "views", "primitives", "excludedPanels.ts"),
      "utf8",
    );

    expect(registry).not.toContain("HiveSimulationPanel");
  });
});

describe("stage replay goes with the panel (R29-b)", () => {
  it("lib/hive/replay.ts does not exist", () => {
    expect(existsSync(join(SRC, "lib", "hive", "replay.ts"))).toBe(false);
  });

  it("its test does not exist", () => {
    expect(existsSync(join(SRC, "lib", "hive", "__tests__", "replay.test.ts"))).toBe(false);
  });

  it("nothing imports it", () => {
    // A bare `./replay` only means this module inside lib/hive; elsewhere it is
    // some other neighbour (the dev gallery has its own replay helper).
    const importers = FILES.filter(
      (file) =>
        /from "[^"]*lib\/hive\/replay"/.test(file.source) ||
        (file.path.startsWith(join("lib", "hive")) && /from "\.\/replay"/.test(file.source)),
    );

    expect(importers.map((file) => file.path)).toEqual([]);
  });
});

describe("the errand machine leaves the floor's path (R23-d)", () => {
  it("HiveCssAgent no longer reads the layout's errands", () => {
    const agent = readFileSync(
      join(SRC, "components", "dashboard", "hive", "HiveCssAgent.tsx"),
      "utf8",
    );

    expect(agent).not.toContain("errands");
    expect(agent).not.toContain("stableErrandIndex");
  });

  it("no component reads HiveAgentState.pulsing or draws the pulse class", () => {
    const offenders = FILES.filter(
      (file) =>
        file.path.startsWith(join("components", "dashboard", "hive")) &&
        /pulsing|agent--pulse/.test(file.source),
    );

    expect(offenders.map((file) => file.path)).toEqual([]);
  });

  it("opens no requestAnimationFrame loop per body (R25-d)", () => {
    // One tiered loop for the whole floor. The agent component is handed a
    // position; it does not schedule its own frames.
    const agent = readFileSync(
      join(SRC, "components", "dashboard", "hive", "HiveCssAgent.tsx"),
      "utf8",
    );

    expect(agent).not.toContain("requestAnimationFrame");
  });
});

describe("the uiStore drops the panel's fields (R28-d)", () => {
  const store = readFileSync(join(SRC, "state", "uiStore.ts"), "utf8");

  it("has no hiveView", () => {
    expect(store).not.toContain("hiveView");
  });

  it("has no hiveSpeedIndex", () => {
    expect(store).not.toContain("hiveSpeedIndex");
  });

  it("keeps hiveSkin, which the floor reads for its layout", () => {
    expect(store).toContain("hiveSkin");
  });
});
