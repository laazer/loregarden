/**
 * The Hive world, built from the live runs holding a lane.
 *
 * `lg-hive-workplace-900`, R5. This used to take one ticket's own stage views
 * and fold them to one entry per agent, which answered a per-ticket question;
 * the Floor is machine-wide and asks who is working right now, so the input is
 * `HiveRunBody[]` — one body per run, keyed on the run id. There is one entry
 * point and no adapter kept for the old shape: every caller moved in the same
 * change.
 *
 * Crews are not expanded. A station staffed by a cast multiplied bodies per
 * agent, which breaks "one character per live run" on any skin that has one.
 *
 * Desks come from `deskAllocation`, so a body keeps its desk while its run is
 * in the feed and status never moves anybody. Surplus bodies stand at the
 * layout's waiting position and are counted, never dropped.
 */

import { allocateDesks } from "./deskAllocation";
import type { HiveCharacterId } from "./cast";
import { getHiveLayout, type HiveLayout } from "./layouts";
import { mapAgentToRole, type HiveCastVariant } from "./roleMap";
import type { HiveRunBody, HiveRunStatus } from "./runBodies";
import {
  HIVE_SKINS,
  HIVE_STATION_IDS,
  type HiveArtifactKind,
  type HiveEventKind,
  type HiveSkinId,
  type HiveStationId,
  resolveHiveSkinId,
  skinLabel,
} from "./skins";

/** Default world positions in tile units (16px tiles). Map is 40×28 tiles. */
export const HIVE_MAP = {
  tileSize: 16,
  width: 40,
  height: 28,
} as const;

export type HiveAgentMotion =
  | "idle"
  | "walking"
  | "working"
  | "waiting"
  | "success"
  | "ghost";

/** What a body's status is called where there is room for a word. */
const STATUS_LABEL: Record<HiveRunStatus, string> = {
  running: "Running",
  awaiting: "Awaiting",
  blocked: "Blocked",
  finished: "Finished",
  pending: "Idle",
  wont_do: "Not done",
  unknown: "Unknown",
};

/** The dot beside a body's name. Tokens only; a literal would not reach a theme. */
const STATUS_COLOR: Record<HiveRunStatus, string> = {
  running: "var(--ac)",
  awaiting: "var(--amb)",
  blocked: "var(--red)",
  finished: "var(--grn)",
  pending: "var(--txm)",
  wont_do: "var(--amb)",
  unknown: "var(--txm)",
};

export interface HiveAgentState {
  /** The run id. One run is one body, so this is the body's identity. */
  id: string;
  /** The agent on the run, or null when the feed named neither a name nor an id. */
  agentId: string | null;
  /** Named sprite, when the skin staffs a station with a cast. */
  character: HiveCharacterId | null;
  name: string;
  status: HiveRunStatus;
  statusLabel: string;
  stage: string;
  skill: string;
  station: HiveStationId;
  cast: HiveCastVariant;
  motion: HiveAgentMotion;
  target: { x: number; y: number };
  desk: { x: number; y: number };
  /** False for a surplus body standing at the waiting position (R8). */
  hasDesk: boolean;
  color: string;
  showTool: boolean;
  active: boolean;
  /** The run this body is, so the view can label it without a second lookup. */
  body: HiveRunBody;
}

export interface HiveStationState {
  id: HiveStationId;
  label: string;
  x: number;
  y: number;
  active: boolean;
  occupiedBy: string[];
}

export interface HiveArtifactFlight {
  id: string;
  kind: HiveArtifactKind;
  label: string;
  from: { x: number; y: number };
  to: { x: number; y: number };
  /** Stable key for transition identity; scene uses this to avoid replaying forever. */
  triggerKey: string;
}

export interface HiveWorldEvent {
  kind: HiveEventKind;
  label: string;
  /** Station the overlay attaches to (error) or waiting prop position. */
  at: { x: number; y: number };
  stationId?: HiveStationId;
}

export interface HiveWorldModel {
  skin: HiveSkinId;
  floorTitle: string;
  layout: HiveLayout;
  agents: HiveAgentState[];
  stations: HiveStationState[];
  flights: HiveArtifactFlight[];
  events: HiveWorldEvent[];
  orchestratorActive: boolean;
  orchestratorLabel: string;
  waitingProp: { x: number; y: number; label: string; visible: boolean };
  receptionist: {
    id: string;
    x: number;
    y: number;
    label: string;
    character: HiveCharacterId;
  } | null;
  idle: boolean;
  /** Run id → desk index, to hand back as `previousDesks` on the next build. */
  deskIndices: Record<string, number>;
  /** How many bodies the desk row could not seat. Never negative. */
  withoutDesk: number;
}

export interface BuildHiveWorldOptions {
  skin: HiveSkinId | string;
  hasErrorArtifact?: boolean;
  /** Previous status snapshot for flight detection: run id → status. */
  previousStatuses?: Record<string, HiveRunStatus>;
  /** The desks bodies held last build: run id → desk index. */
  previousDesks?: Record<string, number>;
}

function formatAgentName(agentId: string | null): string {
  if (agentId === null) return "Unknown agent";
  return agentId.replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
}

/**
 * What the body is doing, as a pose.
 *
 * Liveness decides before status does: a run whose lease stopped renewing is
 * standing still, not working, or a stalled feed reads as twelve busy agents.
 */
function motionForBody(body: HiveRunBody): HiveAgentMotion {
  if (body.liveness !== "live") return "idle";
  switch (body.status) {
    case "running":
      return "working";
    case "awaiting":
    case "blocked":
      return "waiting";
    case "finished":
      return "success";
    case "wont_do":
      return "ghost";
    default:
      return "idle";
  }
}

export function buildHiveWorld(
  bodies: readonly HiveRunBody[],
  options: BuildHiveWorldOptions,
): HiveWorldModel {
  const skin = resolveHiveSkinId(options.skin);
  const { hasErrorArtifact = false, previousStatuses = {}, previousDesks = {} } = options;
  const layout = getHiveLayout(skin);

  const allocation = allocateDesks(
    previousDesks,
    bodies.map((body) => body.id),
    layout.deskRow.length,
  );
  const occupation = new Map<HiveStationId, string[]>();

  const agents: HiveAgentState[] = bodies.map((body): HiveAgentState => {
    const role = mapAgentToRole(body.agentId ?? "");
    const active =
      body.status === "running" || body.status === "blocked" || body.status === "awaiting";

    if (body.status === "running") {
      const list = occupation.get(role.station) ?? [];
      list.push(body.id);
      occupation.set(role.station, list);
    }

    const deskIndex = allocation.indices[body.id];
    const seat = deskIndex === undefined ? layout.waitingPosition : layout.deskRow[deskIndex]!;
    const stage = body.stageKey ?? "";

    return {
      id: body.id,
      agentId: body.agentId,
      // No crew: one run is one body, so nobody brings colleagues.
      character: null,
      name: formatAgentName(body.agentId),
      status: body.status,
      statusLabel: STATUS_LABEL[body.status],
      stage,
      skill: stage,
      station: role.station,
      cast: role.cast,
      motion: motionForBody(body),
      // The desk, always: blocked and awaiting are marked in place rather than
      // walked to the waiting prop (R6-d).
      target: { ...seat },
      desk: { ...seat },
      hasDesk: deskIndex !== undefined,
      color: STATUS_COLOR[body.status],
      showTool: active && Boolean(stage),
      active,
      body,
    };
  });

  const stations: HiveStationState[] = HIVE_STATION_IDS.map((id) => {
    const pos = layout.stationPositions[id];
    const occupiedBy = occupation.get(id) ?? [];
    return {
      id,
      label: skinLabel(skin, id),
      x: pos.x,
      y: pos.y,
      active: occupiedBy.length > 0,
      occupiedBy,
    };
  });

  // Keyed on the run id: two runs of the same agent are two bodies and two
  // independent transitions.
  const flights: HiveArtifactFlight[] = [];
  for (const agent of agents) {
    const prev = previousStatuses[agent.id];
    if (!prev || prev === agent.status) continue;

    if (prev === "pending" && agent.status === "running") {
      flights.push({
        id: `${agent.id}-ctx-${agent.status}`,
        kind: "context",
        label: skinLabel(skin, "context"),
        from: { ...layout.stationPositions.planner_hq },
        to: { ...layout.stationPositions[agent.station] },
        triggerKey: `${agent.id}:pending->running`,
      });
    }

    if (prev === "running" && (agent.status === "finished" || agent.status === "blocked")) {
      flights.push({
        id: `${agent.id}-diff-${agent.status}`,
        kind: "diff",
        label: skinLabel(skin, "diff"),
        from: { ...layout.stationPositions[agent.station] },
        to: { ...layout.stationPositions.planner_hq },
        triggerKey: `${agent.id}:running->${agent.status}`,
      });
    }
  }

  const hasWaiting = agents.some((a) => a.status === "awaiting" || a.status === "blocked");
  const hasBlocked = agents.some((a) => a.status === "blocked");
  const events: HiveWorldEvent[] = [];

  if (hasWaiting) {
    events.push({
      kind: "waiting",
      label: skinLabel(skin, "waiting"),
      at: { ...layout.waitingPosition },
    });
  }

  if (hasBlocked || hasErrorArtifact) {
    const errorStation: HiveStationId =
      agents.find((a) => a.status === "blocked")?.station ?? "coding";
    events.push({
      kind: "error",
      label: skinLabel(skin, "error"),
      at: { ...layout.stationPositions[errorStation] },
      stationId: errorStation,
    });
  }

  return {
    skin,
    floorTitle: HIVE_SKINS[skin].floorTitle,
    layout,
    agents,
    stations,
    flights,
    events,
    orchestratorActive: agents.some((a) => a.active),
    orchestratorLabel: skinLabel(skin, "planner_hq"),
    waitingProp: {
      x: layout.waitingPosition.x,
      y: layout.waitingPosition.y,
      label: skinLabel(skin, "waiting"),
      visible: hasWaiting,
    },
    receptionist: layout.receptionist ? { ...layout.receptionist } : null,
    idle: agents.length === 0,
    deskIndices: allocation.indices,
    withoutDesk: allocation.withoutDesk.length,
  };
}

/**
 * Snapshot for the next build's flight detection, keyed by the run id.
 *
 * One run is one body, so the body id and the transition key are the same
 * thing; keying by agent would collapse two runs of one agent into one.
 */
export function agentStatusSnapshot(
  agents: readonly HiveAgentState[],
): Record<string, HiveRunStatus> {
  const out: Record<string, HiveRunStatus> = {};
  for (const agent of agents) {
    out[agent.id] = agent.status;
  }
  return out;
}
