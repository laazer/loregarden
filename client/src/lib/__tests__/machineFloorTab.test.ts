/**
 * The Floor's placement, and the retirement of the per-ticket Hive tab.
 *
 * `lg-hive-workplace-900`, requirements **R9-a/b** and **R28-b/c**.
 * `machineTabFromPath` falls through to `"capacity"` for anything it does not
 * match, so a missed regex edit shows the Capacity view at `/machine/floor`
 * with no error at all — which is why the path round-trip is asserted in both
 * directions.
 *
 * Note on the spec's wording: the function that resolves a retired tab is
 * `canonicalArtifactTab`, not `retiredArtifactTab` (the latter does not exist).
 *
 * Written before the tab exists.
 */

import {
  ARTIFACT_TABS,
  MACHINE_TABS,
  MORE_ARTIFACT_TABS,
  canonicalArtifactTab,
  isArtifactTab,
  machinePath,
  machineTabFromPath,
} from "../appNavigation";

describe("the Machine page's tabs (R9-a, R9-b)", () => {
  it("is exactly the five, in order", () => {
    expect([...MACHINE_TABS]).toEqual(["capacity", "lanes", "floor", "disk", "tokens"]);
  });

  it("resolves /machine/floor to the floor tab", () => {
    expect(machineTabFromPath("/machine/floor")).toBe("floor");
  });

  it("builds /machine/floor from the floor tab", () => {
    expect(machinePath("floor")).toBe("/machine/floor");
  });

  it("resolves a trailing segment under /machine/floor to the floor tab", () => {
    expect(machineTabFromPath("/machine/floor/")).toBe("floor");
  });

  it("does not resolve a tab the regex merely shares a prefix with", () => {
    // Mutation guard: a regex written `floor?` or without the alternation's
    // boundary matches `/machine/floorplan` and silently shows the Floor.
    expect(machineTabFromPath("/machine/floorboards")).toBe("capacity");
  });

  it("still resolves the four it had", () => {
    expect(machineTabFromPath("/machine")).toBe("capacity");
    expect(machineTabFromPath("/machine/lanes")).toBe("lanes");
    expect(machineTabFromPath("/machine/disk")).toBe("disk");
    expect(machineTabFromPath("/machine/tokens")).toBe("tokens");
  });

  it("round-trips every tab", () => {
    for (const tab of MACHINE_TABS) {
      expect(machineTabFromPath(machinePath(tab))).toBe(tab);
    }
  });
});

describe("the per-ticket Hive tab is retired (R28-b, R28-c)", () => {
  it("offers an agents tab and no hive tab", () => {
    expect(ARTIFACT_TABS).toContain("agents");
    expect(ARTIFACT_TABS).not.toContain("hive");
  });

  it("puts agents behind More, where hive was", () => {
    expect(MORE_ARTIFACT_TABS).toContain("agents");
    expect(MORE_ARTIFACT_TABS).not.toContain("hive");
  });

  it("redirects a bookmarked ?tab=hive to agents rather than 404ing", () => {
    expect(canonicalArtifactTab("hive")).toBe("agents");
  });

  it("no longer accepts hive as a tab of its own", () => {
    expect(isArtifactTab("hive")).toBe(false);
    expect(isArtifactTab("agents")).toBe(true);
  });

  it("leaves the other retired tabs pointing where they did", () => {
    // Mutation guard: rewriting the whole map rather than adding one entry.
    expect(canonicalArtifactTab("logs")).toBe("timeline");
    expect(canonicalArtifactTab("artifacts")).toBe("outputs");
    expect(canonicalArtifactTab("nonsense")).toBeNull();
  });
});
