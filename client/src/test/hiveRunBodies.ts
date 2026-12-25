/**
 * A `HiveRunBody` fixture, for every test that builds a Hive world.
 *
 * `lg-hive-workplace-900`: the world model's input is live runs, not one
 * ticket's `WorkflowStageView[]`, so the fixture every Hive test used moved
 * here rather than being respelled in five files.
 */

import type { HiveRunBody } from "../lib/hive/runBodies";

/** A running, live body. Override whatever the test is about. */
export function runBody(overrides: Partial<HiveRunBody> = {}): HiveRunBody {
  return {
    id: "run-1",
    ticketId: "ticket-1",
    ticketTitle: "A ticket",
    workspaceName: "loregarden",
    workspaceSlug: "loregarden",
    agentId: "backend_implementer",
    stageKey: "implement",
    status: "running",
    elapsedSeconds: 42,
    lastSeenAt: "2026-11-27T11:59:30Z",
    liveness: "live",
    ...overrides,
  };
}

/** `count` distinct running bodies. */
export function runBodies(count: number): HiveRunBody[] {
  return Array.from({ length: count }, (_, n) =>
    runBody({ id: `run-${n}`, ticketId: `ticket-${n}`, agentId: `agent_${n}` }),
  );
}
