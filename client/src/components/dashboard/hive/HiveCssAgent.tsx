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

import { useCallback, type CSSProperties } from "react";

import { BODY_ANIMATION, drawnMotionFor } from "../../../lib/hive/bodyAnimation";
import { floorActivity, floorRunAriaLabel } from "../../../lib/hive/floorText";
import {
  HIVE_WALK_OUT_TILES_PER_S,
  HIVE_WALK_TILES_PER_S,
} from "../../../lib/hive/speed";
import type { HiveDirection } from "../../../lib/hive/spriteBundle/types";
import type { HiveCharacterSprite } from "../../../lib/hive/spriteUrls";
import type { HiveAgentState } from "../../../lib/hive/worldModel";
import { HiveSprite } from "./HiveSprite";
import { type FloorBodyPhase, type FloorBodyPose } from "./useFloorMotion";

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
  /**
   * The direction the floor holds for this body (criterion 1). A data attribute and
   * deliberately NOT part of any accessible name: `floorText`'s status word already
   * carries the state in words, so the animation is a redundant encoding of it, and
   * "facing east" read aloud on every body tells an operator nothing (D12).
   */
  facing: HiveDirection;
  /**
   * What the bundle resolved for this body, or null where it draws a static sprite.
   * Null is also what keeps the 2px bob: with no bundle frames to draw, the bob is
   * still the only walk cycle this floor has (D9).
   */
  drawnAnimation: string | null;
  /** Hands the bundle cell to the floor's loop, which then owns the frame it draws. */
  registerCell: (id: string, element: HTMLElement | null) => void;
  /**
   * Where this body stands, and how its bob is phased, at the instant being rendered
   * (`lg-hive-office-3540`). Null only on the render that first mounts a body, before
   * the floor's layout effect has diffed it; the loop's imperative paint writes the
   * position then, and the effect's publishes bring this one along on the next render.
   *
   * Rendered rather than written imperatively because the claims it answers — a floor
   * drawn at an arbitrary instant with no frame pumped, and a remount that resumes
   * mid-stride — are claims about a render. It is the SAME pure function the loop's
   * paint reads, so the two cannot disagree.
   */
  pose: FloorBodyPose | null;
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
  facing,
  drawnAnimation,
  registerCell,
  pose,
}: HiveCssAgentProps) {
  const activity = floorActivity(agent.status, agent.body.liveness);
  const label = floorRunAriaLabel(agent.body, activity);
  const askedAnimation = BODY_ANIMATION[drawnMotionFor(agent.motion, phase !== null)].animation;
  // Stable, so the cell is handed over on mount and unmount and not detached and
  // re-attached on every unrelated re-render: the floor paints on handover, and a
  // fresh closure each render would turn every re-render into a repaint of the floor.
  const handOverCell = useCallback(
    (element: HTMLElement | null) => registerCell(agent.id, element),
    [agent.id, registerCell],
  );
  // D9: the bob and bundle walk frames are two stand-ins for one cycle, so the bob
  // comes off exactly where the frames go on — per element, while this body walks.
  const bundleFrames = drawnAnimation !== null && phase !== null;
  // Left/top rather than a transform: three suites read `style.left`/`style.top` and
  // this ticket's criterion 5 forbids moving an assertion (design D5, an accepted
  // limit against motion_v1 — the per-frame relayout is a smell for its own ticket).
  const placement: CSSProperties =
    pose === null ? {} : { left: pose.left, top: pose.top };
  // D4: the bob is resumed by a negative delay, never by re-keying the element. A
  // re-key would unmount it every frame and lose MachineFloorView's focus return.
  const bobStyle: CSSProperties | undefined =
    pose?.bobDelayMs == null ? undefined : { animationDelay: `${pose.bobDelayMs}ms` };

  return (
    <div
      ref={(element) => registerBody(agent.id, element)}
      role="button"
      tabIndex={-1}
      data-testid="floor-character"
      data-run-id={agent.id}
      data-at-desk={phase === null ? "true" : "false"}
      data-walk-speed={phase === "out" ? HIVE_WALK_OUT_TILES_PER_S : HIVE_WALK_TILES_PER_S}
      data-walk-in-speed={HIVE_WALK_TILES_PER_S}
      data-facing={facing}
      data-motion-animation={askedAnimation}
      data-drawn-animation={drawnAnimation ?? undefined}
      aria-label={label}
      className={`hive-css__agent hive-css__agent--${agent.motion}${phaseClasses(phase)}${
        bundleFrames ? " hive-css__agent--bundle-frames" : ""
      }`}
      style={{ color: agent.color, ...placement }}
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
        style={bobStyle}
        alt={agent.name}
        cellRef={drawnAnimation !== null ? handOverCell : undefined}
      />
    </div>
  );
}
