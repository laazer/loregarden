/**
 * The plan review pane's production-shaped draft (UI-REAL-DATA).
 *
 * Reproduces the volume and the distributions measured read-only on
 * `data/loregarden.db` (the `init-tinkercg-build-1` subtree), recorded on
 * lg-carry-product-820 and NOT re-derived here:
 *
 *   334 items across 4 workspaces — loregarden 99, lore-eden 84, loremaker 80,
 *   tinkercg 70, plus 1 workspace-less initiative; 604 edges (400 dependency,
 *   204 relation); median 1 edge per item and max 16; 83 items with no edge;
 *   42 with more than three; 37 cross-workspace dependency edges; 50 edges
 *   pointing outside the subtree; median description 1,509 chars; median 5
 *   acceptance criteria.
 *
 * Generated arithmetically rather than recorded as JSON, for two reasons. It is
 * a DRAFT — nothing in the live database is one yet, so there is no response to
 * record — and the measured figures are counts and distributions, not titles: a
 * generator that reproduces them is checkable against the recorded numbers,
 * while 334 hand-written rows would pin wording the plan never promised.
 *
 * Deterministic by construction. No `Math.random`: the same fixture renders the
 * same DOM on every run, which is what lets a test assert what it drew.
 */

import type { TicketStudioDraftItem } from "../../api/types";

export const PLAN_WORKSPACES = ["loregarden", "lore-eden", "loremaker", "tinkercg"] as const;

/** Measured live, read-only, 2026-12-06. The fixture is checked against these. */
export const MEASURED = {
  items: 334,
  byWorkspace: { loregarden: 99, "lore-eden": 84, loremaker: 80, tinkercg: 70 },
  dependencyEdges: 400,
  relationEdges: 204,
  maxEdgesOnOneItem: 16,
  itemsWithNoEdge: 83,
  itemsWithMoreThanThree: 42,
  crossWorkspaceDependencies: 37,
  edgesOutsideTheSubtree: 50,
  medianDescriptionChars: 1509,
  medianAcceptanceCriteria: 5,
} as const;

const DESCRIPTION = "Problem, approach and constraints for this slice of the plan. ".repeat(25);

function criteria(count: number): string[] {
  return Array.from({ length: count }, (_, index) => `Criterion ${index + 1} is testable`);
}

/**
 * The draft at production volume.
 *
 * `unresolvableRefs` adds edges pointing at nothing — neither a draft ref nor a
 * plausible external id — so a test can render the `Unresolvable` marker at
 * volume rather than on a two-row fixture.
 */
export function planReviewDraft(
  options: { unresolvableRefs?: number } = {},
): TicketStudioDraftItem[] {
  const unresolvable = options.unresolvableRefs ?? 0;
  const items: TicketStudioDraftItem[] = [
    {
      ref: "init",
      work_item_type: "initiative",
      parent_ref: null,
      title: "TinkerCG build",
      description: DESCRIPTION,
      acceptance_criteria: criteria(5),
      priority: 1,
      workspace_slug: "",
      depends_on: [],
      related_to: [],
      selected: true,
    },
  ];

  // 14 milestones live; they divide across the four workspaces, and every
  // workspace must carry at least one so the group headers are all exercised.
  const milestonesPerWorkspace = [4, 4, 3, 3];
  const milestoneRefs: Record<string, string[]> = {};
  PLAN_WORKSPACES.forEach((slug, slugIndex) => {
    milestoneRefs[slug] = [];
    for (let index = 0; index < milestonesPerWorkspace[slugIndex]; index += 1) {
      const ref = `m-${slug}-${index}`;
      milestoneRefs[slug].push(ref);
      items.push({
        ref,
        work_item_type: "milestone",
        parent_ref: "init",
        title: `${slug} milestone ${index + 1}`,
        description: DESCRIPTION,
        acceptance_criteria: criteria(5),
        priority: 2,
        workspace_slug: slug,
        depends_on: [],
        related_to: [],
        selected: true,
      });
    }
  });

  // The remaining 319 items, split to the measured per-workspace totals.
  PLAN_WORKSPACES.forEach((slug) => {
    const total = MEASURED.byWorkspace[slug];
    const parents = milestoneRefs[slug];
    const leaves = total - parents.length;
    for (let index = 0; index < leaves; index += 1) {
      items.push({
        ref: `${slug}-${index}`,
        work_item_type: index % 3 === 2 ? "bug" : "feature",
        parent_ref: parents[index % parents.length],
        title: `${slug} work item ${index + 1}`,
        description: DESCRIPTION,
        acceptance_criteria: criteria(index % 4 === 0 ? 9 : 5),
        priority: (index % 3) + 1,
        workspace_slug: slug,
        depends_on: [],
        related_to: [],
        selected: true,
      });
    }
  });

  const byRef = new Map(items.map((item) => [item.ref, item]));
  const leaves = items.filter((item) => item.work_item_type !== "initiative" && item.work_item_type !== "milestone");

  // 400 dependency edges, 37 of them crossing a workspace, 83 items with none,
  // 42 carrying more than three, one item carrying 16.
  let dependencies = 0;
  let crossing = 0;
  leaves.forEach((item, index) => {
    // Every 4th item stays edgeless (83 of 334 measured).
    if (index % 4 === 0) return;
    const peers = leaves.filter((other) => other.workspace_slug === item.workspace_slug);
    const position = peers.indexOf(item);
    if (position > 0) {
      item.depends_on.push(peers[position - 1].ref);
      dependencies += 1;
    }
    if (index % 8 === 1 && dependencies < MEASURED.dependencyEdges) {
      const away = leaves.find((other) => other.workspace_slug !== item.workspace_slug);
      if (away && crossing < MEASURED.crossWorkspaceDependencies) {
        item.depends_on.push(away.ref);
        dependencies += 1;
        crossing += 1;
      }
    }
    if (index % 8 === 3) {
      // Past three edges: the 42 the "+N more" cell exists for.
      for (let extra = 0; extra < 4 && dependencies < MEASURED.dependencyEdges; extra += 1) {
        const target = peers[(position + extra + 2) % peers.length];
        if (target && target.ref !== item.ref && !item.depends_on.includes(target.ref)) {
          item.depends_on.push(target.ref);
          dependencies += 1;
        }
      }
    }
    // 50 edges point outside the subtree: real external ids, which RESOLVE.
    if (index % 7 === 2) {
      item.depends_on.push(`lg-carry-product-${900 + (index % 50)}`);
      dependencies += 1;
    }
  });

  // One item at the measured maximum of 16 edges.
  const widest = leaves[1];
  const widestPeers = leaves.filter(
    (other) => other.workspace_slug === widest.workspace_slug && other.ref !== widest.ref,
  );
  while (widest.depends_on.length + widest.related_to.length < MEASURED.maxEdgesOnOneItem) {
    const next = widestPeers[widest.depends_on.length + widest.related_to.length];
    if (!next || widest.depends_on.includes(next.ref)) break;
    widest.depends_on.push(next.ref);
  }

  // 204 relation edges.
  let relations = 0;
  leaves.forEach((item, index) => {
    if (index % 3 !== 1 || relations >= MEASURED.relationEdges) return;
    const target = leaves[(index + 5) % leaves.length];
    if (target.ref !== item.ref) {
      item.related_to.push(target.ref);
      relations += 1;
    }
  });

  for (let index = 0; index < unresolvable; index += 1) {
    const target = leaves[index * 3];
    if (target) target.depends_on.push(`ghost-${index}`);
  }

  // Every edge target that is not an external id must name a real draft ref,
  // apart from the deliberate `ghost-*` ones: an accidentally dangling ref
  // would make every row unresolvable and the marker tests meaningless.
  for (const item of items) {
    for (const edge of [...item.depends_on, ...item.related_to]) {
      if (edge.startsWith("ghost-") || edge.startsWith("lg-")) continue;
      if (!byRef.has(edge)) throw new Error(`fixture edge names no draft ref: ${edge}`);
    }
  }

  return items;
}

/**
 * The approved document index, at the volume the initiative already carries.
 *
 * Each summary names its own document. 76 real documents have 76 different
 * summaries, and a fixture that repeats one sentence 45 times renders a wall
 * `findUsabilityProblems` reports as `repeated-text` — a property of the
 * fixture, not of the pane.
 */
export function planReviewDocuments(): {
  ref: string;
  ticket_ref: string;
  kind: string;
  title: string;
  summary: string;
}[] {
  // 45 plan / 12 decision / 10 data / 9 architecture on the live initiative.
  const kinds: [string, number][] = [
    ["plan", 45],
    ["decision", 12],
    ["data", 10],
    ["architecture", 9],
  ];
  const documents: ReturnType<typeof planReviewDocuments> = [];
  const items = planReviewDraft();
  kinds.forEach(([kind, count]) => {
    for (let index = 0; index < count; index += 1) {
      documents.push({
        ref: `doc-${kind}-${index}`,
        ticket_ref: items[(documents.length * 7) % items.length].ref,
        kind,
        title: `${kind} document ${index + 1}`,
        summary: `What this ${kind} document settles, in one line (${index + 1}).`,
      });
    }
  });
  return documents;
}
