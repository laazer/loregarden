/**
 * One character on the floor: one live run.
 *
 * `lg-hive-workplace-900`. It schedules no frames of its own — the floor owns
 * the single tiered loop (`useFloorMotion`) and writes this element's position
 * — and it runs no idle flavour motion: that showed no state change and left
 * the floor's path with the wandering and the badge pulse.
 *
 * It is a `role="button"` rather than the `Button` primitive because it must be
 * clickable and reachable by assistive technology while **not** being a tab
 * stop: twelve duplicate stops for rows that already exist is noise, and the
 * DOM list is the declared keyboard twin. A real `<button tabindex="-1">` still
 * matches `button:not([disabled])`, which is how a tab-order test counts stops.
 */

import { floorActivity, floorRunAriaLabel } from "../../../lib/hive/floorText";
import type { HiveCharacterSprite } from "../../../lib/hive/spriteUrls";
import type { HiveAgentState } from "../../../lib/hive/worldModel";
import { HiveSprite } from "./HiveSprite";
import {
  FLOOR_WALK_IN_TILES_PER_S,
  FLOOR_WALK_OUT_TILES_PER_S,
  type FloorBodyPhase,
} from "./useFloorMotion";

interface HiveCssAgentProps {
  agent: HiveAgentState;
  /** What the floor's loop has this body doing, or null for standing still. */
  phase: FloorBodyPhase | null;
  /** The cast sprite to draw: a bundle pose, a legacy url, or neither. */
  avatar: HiveCharacterSprite;
  avatarFallback: string;
  /** Open what this run leads to. Omitted where the floor is not interactive. */
  onActivate?: (agent: HiveAgentState) => void;
  registerBody: (id: string, element: HTMLElement | null) => void;
}

function phaseClasses(phase: FloorBodyPhase | null): string {
  if (phase === null) return "";
  return ` hive-css__agent--walking hive-css__agent--walk-${phase}`;
}

export function HiveCssAgent({
  agent,
  phase,
  avatar,
  avatarFallback,
  onActivate,
  registerBody,
}: HiveCssAgentProps) {
  const activity = floorActivity(agent.status, agent.body.liveness);
  const label = floorRunAriaLabel(agent.body, activity);

  return (
    <div
      ref={(element) => registerBody(agent.id, element)}
      role="button"
      tabIndex={-1}
      data-testid="floor-character"
      data-run-id={agent.id}
      data-at-desk={phase === null ? "true" : "false"}
      data-walk-speed={phase === "out" ? FLOOR_WALK_OUT_TILES_PER_S : FLOOR_WALK_IN_TILES_PER_S}
      data-walk-in-speed={FLOOR_WALK_IN_TILES_PER_S}
      aria-label={label}
      className={`hive-css__agent hive-css__agent--${agent.motion}${phaseClasses(phase)}`}
      style={{ color: agent.color }}
      onClick={onActivate ? () => onActivate(agent) : undefined}
      // Not a tab stop (the list is the keyboard twin), but focus does land
      // here programmatically — closing the approval drawer returns it to the
      // character that opened it — so Enter and Space work from there.
      onKeyDown={
        onActivate
          ? (event) => {
              if (event.key !== "Enter" && event.key !== " ") return;
              event.preventDefault();
              onActivate(agent);
            }
          : undefined
      }
    >
      <div className="hive-css__agent-card">
        <div className="hive-css__agent-name">{agent.name}</div>
        <div
          className={`hive-css__agent-status ${activity.className}`}
          data-testid="floor-character-activity"
        >
          {activity.text}
        </div>
      </div>
      {activity.kind === "unknown" ? (
        <span
          className="hive-css__agent-unknown"
          data-testid="floor-unknown-badge"
          aria-hidden
        >
          ?
        </span>
      ) : null}
      <HiveSprite
        spriteKey={agent.character ?? agent.cast}
        sprite={avatar}
        fallbackText={avatarFallback}
        className="hive-css__agent-avatar"
        alt={agent.name}
      />
    </div>
  );
}
