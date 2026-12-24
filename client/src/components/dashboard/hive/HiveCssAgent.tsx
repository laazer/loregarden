import { useEffect, useRef, type CSSProperties } from "react";

import { usePrefersReducedMotion } from "../../../hooks/usePrefersReducedMotion";

import { poseAt, retarget, type AgentPose, type AgentSegment } from "../../../lib/hive/agentMotion";
import { tilePercent } from "../../../lib/hive/coords";
import type { HiveOfficeErrand } from "../../../lib/hive/layouts/officeplaceLayout";
import type { TilePoint, WalkGrid } from "../../../lib/hive/pathfinding";
import { HIVE_AGENT_MOTION_MS, hiveScaledMs, type HiveSpeedMultiplier } from "../../../lib/hive/speed";
import type { HiveCharacterSprite } from "../../../lib/hive/spriteUrls";
import type { HiveAgentMotion, HiveAgentState } from "../../../lib/hive/worldModel";
import { useHiveClock, type HiveClockValue } from "./HiveClock";
import { HiveSprite } from "./HiveSprite";

interface HiveCssAgentProps {
  agent: HiveAgentState;
  map: { width: number; height: number };
  grid: WalkGrid;
  errands: HiveOfficeErrand[];
  speedMultiplier: HiveSpeedMultiplier;
  avatar: HiveCharacterSprite;
  avatarFallback: string;
}

/** The walk an agent is on, kept in the clock's ledger so it outlives this component. */
interface AgentTrack {
  segment: AgentSegment;
  desk: TilePoint;
  target: TilePoint;
  motion: HiveAgentMotion;
  grid: WalkGrid;
}

const samePoint = (a: TilePoint, b: TilePoint) => a.x === b.x && a.y === b.y;

/** The agent's current walk, starting a new one when its desk, target, motion or grid changed. */
function trackSegment(
  clock: HiveClockValue,
  agent: HiveAgentState,
  grid: WalkGrid,
  errands: readonly HiveOfficeErrand[],
  sceneNow: number,
): AgentSegment {
  const key = `agent:${agent.id}`;
  const prev = clock.recall<AgentTrack | null>(key, () => null);
  if (
    prev &&
    samePoint(prev.desk, agent.desk) &&
    samePoint(prev.target, agent.target) &&
    prev.motion === agent.motion &&
    prev.grid === grid
  ) {
    return prev.segment;
  }
  const segment =
    prev && samePoint(prev.desk, agent.desk)
      ? retarget(
          prev.segment,
          agent.target,
          sceneNow,
          grid,
          agent.desk,
          poseAt(prev.segment, errands, prev.desk, prev.motion, sceneNow, agent.id, prev.grid).tile,
        )
      : retarget(null, agent.target, sceneNow, grid, agent.desk);
  clock.store<AgentTrack>(key, {
    segment,
    desk: { ...agent.desk },
    target: { ...agent.target },
    motion: agent.motion,
    grid,
  });
  return segment;
}

/**
 * A walking avatar's bob is paused and scrubbed to the walk's elapsed time, so the frame it
 * shows is a function of the clock and a remount picks up the same frame.
 */
function avatarMotionStyle(pose: AgentPose, speedMultiplier: number): CSSProperties {
  if (!pose.walking) return {};
  return {
    animationDelay: `${-pose.walkElapsedMs / speedMultiplier}ms`,
    animationPlayState: "paused",
  };
}

function statusText(agent: HiveAgentState, pose: AgentPose): string {
  return pose.errandLabel ?? `${agent.statusLabel} · ${agent.stage}`;
}

export function HiveCssAgent({
  agent,
  map,
  grid,
  errands,
  speedMultiplier,
  avatar,
  avatarFallback,
}: HiveCssAgentProps) {
  const clock = useHiveClock();
  const rootRef = useRef<HTMLDivElement>(null);
  const statusRef = useRef<HTMLDivElement>(null);
  const reducedMotion = usePrefersReducedMotion();

  const poseNow = (): AgentPose => {
    const sceneNow = clock.sceneNow();
    const segment = trackSegment(clock, agent, grid, errands, sceneNow);
    if (reducedMotion) {
      // No walk and no errands: the agent stands where its state puts it.
      return {
        tile: { ...agent.target },
        walking: false,
        walkElapsedMs: 0,
        errandLabel: null,
      };
    }
    return poseAt(segment, errands, agent.desk, agent.motion, sceneNow, agent.id, grid);
  };

  const pose = poseNow();
  const pos = tilePercent(pose.tile, map);
  const status = statusText(agent, pose);

  // React does not re-render per frame: between renders the pose is written straight to the DOM.
  useEffect(() => {
    if (reducedMotion) return undefined;
    const apply = () => {
      const el = rootRef.current;
      if (!el) return;
      const next = poseNow();
      const at = tilePercent(next.tile, map);
      el.style.left = at.left;
      el.style.top = at.top;
      el.classList.toggle("hive-css__agent--walking", next.walking);
      const avatarEl = el.querySelector<HTMLElement>(".hive-css__agent-avatar");
      if (avatarEl) {
        const motion = avatarMotionStyle(next, speedMultiplier);
        avatarEl.style.animationDelay = motion.animationDelay ?? "";
        avatarEl.style.animationPlayState = motion.animationPlayState ?? "";
      }
      const text = statusText(agent, next);
      if (statusRef.current && statusRef.current.textContent !== text) statusRef.current.textContent = text;
    };
    let raf = 0;
    const tick = () => {
      apply();
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  });

  return (
    <div
      ref={rootRef}
      className={`hive-css__agent hive-css__agent--${agent.motion}${
        agent.pulsing ? " hive-css__agent--pulse" : ""
      }${pose.walking ? " hive-css__agent--walking" : ""}`}
      style={{ left: pos.left, top: pos.top, color: agent.color }}
      title={`${agent.name} · ${agent.statusLabel} · ${agent.stage}`}
    >
      {agent.lead ? (
        <div className="hive-css__agent-card">
          <div className="hive-css__agent-name">{agent.name}</div>
          <div ref={statusRef} className="hive-css__agent-status">
            {status}
          </div>
          {agent.showTool ? <div className="hive-css__agent-skill">▸ {agent.skill}</div> : null}
        </div>
      ) : null}
      <HiveSprite
        spriteKey={agent.character ?? agent.cast}
        sprite={avatar}
        fallbackText={avatarFallback}
        className="hive-css__agent-avatar"
        alt={agent.name}
        style={avatarMotionStyle(pose, speedMultiplier)}
      />
    </div>
  );
}

export const hiveAgentStepMs = (speed: HiveSpeedMultiplier) => hiveScaledMs(HIVE_AGENT_MOTION_MS, speed);
