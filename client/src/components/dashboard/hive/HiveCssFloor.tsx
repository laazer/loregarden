import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";

import { usePrefersReducedMotion } from "../../../hooks/usePrefersReducedMotion";

import { tilePercent, tileTranslate } from "../../../lib/hive/coords";
import { floorBackgroundStyle, resolveSkinSprites } from "../../../lib/hive/spriteUrls";
import {
  HIVE_FLYER_FADE_MS,
  HIVE_FLYER_MOTION_MS,
  hiveScaledMs,
  type HiveSpeedMultiplier,
} from "../../../lib/hive/speed";
import type { HiveWorldModel } from "../../../lib/hive/worldModel";
import type { HiveAgentState } from "../../../lib/hive/worldModel";
import { HiveCssAgent } from "./HiveCssAgent";
import { HiveCssRooms } from "./HiveCssRooms";
import { HiveDebugOverlay } from "./HiveDebugOverlay";
import { HiveFloorReadings } from "./HiveFloorReadings";
import { useFloorMotion } from "./useFloorMotion";
import "./HiveCssFloor.css";

interface HiveCssFloorProps {
  model: HiveWorldModel;
  speedMultiplier?: HiveSpeedMultiplier;
  /**
   * The read behind this floor failed and what is drawn is the last good
   * answer. Dims it, so a stalled feed cannot read as a busy office.
   */
  dimmed?: boolean;
  /** What a character leads to. Omitted where the floor is not interactive. */
  onActivateBody?: (agent: HiveAgentState) => void;
}

function SpriteOrFallback({
  src,
  className,
  alt,
  fallback,
}: {
  src: string | null;
  className: string;
  alt: string;
  fallback?: string;
}) {
  if (src) {
    return <img className={className} src={src} alt={alt} draggable={false} />;
  }
  return (
    <div className={className} aria-hidden>
      {fallback ?? null}
    </div>
  );
}

/**
 * DOM/CSS floor — no Pixi. Safe for Dashboard critical path.
 * Agents animate with CSS transitions when their target tiles change.
 */
export function HiveCssFloor({
  model,
  speedMultiplier = 1,
  dimmed = false,
  onActivateBody,
}: HiveCssFloorProps) {
  const flyerSeen = useRef(new Set<string>());
  const flyersRef = useRef<HTMLDivElement>(null);
  // Calibration overlay for the walk grid + hand-placed positions. Off by default;
  // enable with ?hiveDebug in the URL, or toggle with Alt+G (handy in the desktop app).
  const [debug, setDebug] = useState(
    () => typeof window !== "undefined" && new URLSearchParams(window.location.search).has("hiveDebug"),
  );
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey && (e.key === "g" || e.key === "G")) setDebug((d) => !d);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const reducedMotion = usePrefersReducedMotion();
  const motion = useFloorMotion({
    agents: model.agents,
    layout: model.layout,
    reducedMotion,
    debug,
  });
  const sprites = useMemo(() => resolveSkinSprites(model.skin), [model.skin]);
  const { layout } = model;
  const map = layout.map;
  const hasRooms = layout.rooms.length > 0;
  const hasScenery = Boolean(sprites.scenery);
  // A background image IS the floor: it replaces the drawn rooms/desks/props, but
  // the NPC data layer (agents, stations, receptionist) still renders on top.
  const drawFloorPlan = hasRooms && !hasScenery;
  const hideStationSprites = layout.hideStationSprites && (hasScenery || hasRooms);

  // Letterbox to the background image's own aspect so it fills without stretching,
  // re-reading whenever the image (or skin) changes.
  const [bgAspect, setBgAspect] = useState<number | null>(null);
  useEffect(() => {
    if (!sprites.scenery) {
      setBgAspect(null);
      return;
    }
    let live = true;
    const img = new Image();
    img.onload = () => {
      if (live && img.naturalHeight > 0) setBgAspect(img.naturalWidth / img.naturalHeight);
    };
    img.src = sprites.scenery;
    return () => {
      live = false;
    };
  }, [sprites.scenery]);

  const floorAspect = hasScenery && bgAspect ? bgAspect : map.width / map.height;

  const flyerMotionMs = hiveScaledMs(HIVE_FLYER_MOTION_MS, speedMultiplier);
  const flyerFadeMs = hiveScaledMs(HIVE_FLYER_FADE_MS, speedMultiplier);
  const motionStyle = useMemo(
    () =>
      ({
        "--hive-flyer-ms": `${flyerMotionMs}ms`,
        "--hive-map-aspect": `${floorAspect}`,
        "--hive-map-w": `${map.width}`,
        "--hive-map-h": `${map.height}`,
      }) as CSSProperties,
    [flyerMotionMs, floorAspect, map.width, map.height],
  );

  useEffect(() => {
    flyerSeen.current.clear();
  }, [model.skin]);

  useEffect(() => {
    const host = flyersRef.current;
    if (!host || hasScenery) return;
    for (const flight of model.flights) {
      if (flyerSeen.current.has(flight.triggerKey)) continue;
      flyerSeen.current.add(flight.triggerKey);
      const el = document.createElement("div");
      el.className = `hive-css__flyer hive-css__flyer--${flight.kind}`;
      el.title = flight.label;
      const art = sprites.artifact[flight.kind];
      if (art) {
        const img = document.createElement("img");
        img.src = art;
        img.alt = flight.label;
        img.draggable = false;
        img.className = "hive-css__flyer-img";
        el.appendChild(img);
      }
      el.style.translate = tileTranslate(flight.from, map);
      host.appendChild(el);
      requestAnimationFrame(() => {
        el.style.translate = tileTranslate(flight.to, map);
        el.style.opacity = "0";
      });
      window.setTimeout(() => el.remove(), flyerFadeMs);
    }
  }, [model.flights, sprites.artifact, flyerFadeMs, map, hasScenery]);

  const hq = tilePercent(layout.stationPositions.planner_hq, map);
  const wait = tilePercent(layout.waitingPosition, map);
  const errorEvent = model.events.find((e) => e.kind === "error");
  const floorStyle = {
    ...floorBackgroundStyle(sprites.floor, sprites.scenery),
    ...motionStyle,
  };

  return (
    <div
      ref={motion.registerScene}
      data-testid="machine-floor-scene"
      data-frame-samples={debug ? String(motion.readings?.frameP50 ?? "") : undefined}
      className={`hive-css hive-css--${model.skin}${hasScenery ? " hive-css--scenery" : sprites.floor ? " hive-css--has-floor" : ""}${hasRooms ? " hive-css--rooms" : ""}${dimmed ? " hive-css--stale" : ""}`}
      style={floorStyle}
      aria-label={`${model.floorTitle} simulation`}
    >
      {drawFloorPlan ? (
        <HiveCssRooms
          rooms={layout.rooms}
          desks={layout.floorDesks}
          props={layout.floorProps}
          doors={layout.doors}
          map={map}
        />
      ) : null}

      {model.stations
        .filter((station) => station.id !== "planner_hq")
        .map((station) => {
          const pos = tilePercent({ x: station.x, y: station.y }, map);
          const errored = errorEvent?.stationId === station.id;
          return (
            <div
              key={station.id}
              className={`hive-css__station${station.active ? " hive-css__station--active" : ""}${
                errored ? " hive-css__station--error" : ""
              }${hideStationSprites ? " hive-css__station--marker" : ""}`}
              style={pos}
              title={station.label}
            >
              <div className="hive-css__station-label hive-css__nameplate">{station.label}</div>
              {hideStationSprites ? (
                <div className="hive-css__station-marker" aria-hidden />
              ) : (
                <SpriteOrFallback
                  src={sprites.station[station.id]}
                  className="hive-css__station-sprite"
                  alt={station.label}
                />
              )}
              {errored ? (
                <div className="hive-css__station-error">
                  <SpriteOrFallback
                    src={sprites.event.error}
                    className="hive-css__event-badge"
                    alt={errorEvent.label}
                  />
                  <span>{errorEvent.label}</span>
                </div>
              ) : null}
            </div>
          );
        })}

      {layout.zones.map((zone) => (
        <div
          key={zone.id}
          className="hive-css__zone"
          style={tilePercent({ x: zone.x, y: zone.y }, map)}
        >
          <span className="hive-css__nameplate hive-css__nameplate--muted">
            {zone.label}
          </span>
        </div>
      ))}

      <div
        className={`hive-css__god${model.orchestratorActive ? " hive-css__god--active" : ""}${
          hideStationSprites ? " hive-css__god--marker" : ""
        }`}
        style={hq}
      >
        <div className="hive-css__god-label hive-css__nameplate">{model.orchestratorLabel}</div>
        {hideStationSprites ? (
          <div className="hive-css__god-marker" aria-hidden />
        ) : (
          <SpriteOrFallback
            src={sprites.station.planner_hq}
            className="hive-css__god-icon"
            alt={model.orchestratorLabel}
          />
        )}
      </div>

      {model.receptionist ? (
        <div
          className="hive-css__resident"
          data-testid="hive-receptionist"
          style={tilePercent(model.receptionist, map)}
          title={model.receptionist.label}
        >
          <SpriteOrFallback
            src={sprites.character[model.receptionist.character] ?? sprites.agent.worker}
            className="hive-css__resident-sprite"
            alt={model.receptionist.label}
            fallback={model.receptionist.label}
          />
        </div>
      ) : null}

      {/* The MDR four at their desks. No body wears their faces now that crews
          are not expanded, so none of them has to step aside. */}
      {layout.mdrStaff
        .map((staff) => (
          <div
            key={staff.id}
            className="hive-css__resident"
            data-testid={`hive-mdr-${staff.id}`}
            style={tilePercent(staff, map)}
            title={staff.label}
          >
            <SpriteOrFallback
              src={sprites.character[staff.character] ?? sprites.agent.tester}
              className="hive-css__resident-sprite"
              alt={staff.label}
              fallback={staff.label}
            />
          </div>
        ))}

      {model.waitingProp.visible && !hasScenery ? (
        <div className="hive-css__waiting" style={wait} title={model.waitingProp.label}>
          <div className="hive-css__waiting-label hive-css__nameplate">{model.waitingProp.label}</div>
          <SpriteOrFallback
            src={sprites.event.waiting}
            className="hive-css__waiting-sprite"
            alt={model.waitingProp.label}
          />
        </div>
      ) : null}

      {[...model.agents, ...motion.departing].map((agent) => (
        <HiveCssAgent
          key={agent.id}
          agent={agent}
          phase={motion.phases[agent.id] ?? null}
          onActivate={onActivateBody}
          registerBody={motion.registerBody}
          avatarSrc={
            (agent.character ? sprites.character[agent.character] : null) ??
            sprites.agent[agent.cast]
          }
          avatarFallback={agent.name.slice(0, 2)}
        />
      ))}

      <div ref={flyersRef} className="hive-css__flyers" aria-hidden />

      {debug ? <HiveDebugOverlay layout={layout} /> : null}
      {motion.readings ? (
        <HiveFloorReadings readings={motion.readings} />
      ) : null}
    </div>
  );
}
