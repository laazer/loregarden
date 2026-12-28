import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";

import { usePrefersReducedMotion } from "../../../hooks/usePrefersReducedMotion";

import { HIVE_INITIAL_FACING } from "../../../lib/hive/bodyAnimation";
import { tilePercent, tileTranslate } from "../../../lib/hive/coords";
import { HIVE_SPRITE_BUNDLE } from "../../../lib/hive/spriteBundle";
import {
  floorBackgroundStyle,
  resolveSkinSprites,
  withGenericFallback,
} from "../../../lib/hive/spriteUrls";
import {
  HIVE_FLYER_FADE_MS,
  HIVE_FLYER_MOTION_MS,
  hiveScaledMs,
  type HiveSpeedMultiplier,
} from "../../../lib/hive/speed";
import type { SpriteBundle } from "../../../lib/hive/spriteBundle/types";
import type {
  HiveAgentState,
  HiveArtifactFlight,
  HiveWorldModel,
} from "../../../lib/hive/worldModel";
import { useHiveClock, type HiveClockValue } from "./HiveClock";
import { HiveCssAgent } from "./HiveCssAgent";
import { HiveCssRooms } from "./HiveCssRooms";
import { HiveDebugOverlay } from "./HiveDebugOverlay";
import { HiveFloorReadings } from "./HiveFloorReadings";
import { HiveSprite } from "./HiveSprite";
import { HiveSpritePanel } from "./HiveSpritePanel";
import { useFloorMotion } from "./useFloorMotion";
import "./HiveCssFloor.css";

interface HiveCssFloorProps {
  model: HiveWorldModel;
  speedMultiplier?: HiveSpeedMultiplier;
  /**
   * The bundle these bodies draw from, injected rather than imported so a surface
   * that has one can animate before `bundleData.ts` ships the real thing
   * (lg-hive-office-2783, spec R9/R10). Omitted on the live floor, which falls back
   * to `HIVE_SPRITE_BUNDLE` and so takes the static-sprite branch for every body.
   */
  bundle?: SpriteBundle;
  /**
   * The read behind this floor failed and what is drawn is the last good
   * answer. Dims it, so a stalled feed cannot read as a busy office.
   */
  dimmed?: boolean;
  /** What a character leads to. Omitted where the floor is not interactive. */
  onActivateBody?: (agent: HiveAgentState) => void;
  /**
   * Force the `?hiveDebug` / Alt+G seam on, so the floor cost readings render without
   * a query string a dev page cannot set. The dev floor case page's volume case is
   * where criterion 5's frameP95 is read from (lg-hive-office-2783, D4).
   */
  debug?: boolean;
}

const FLYER_KEY_PREFIX = "flyer:";

function flyerKey(flight: HiveArtifactFlight): string {
  return `${FLYER_KEY_PREFIX}${flight.triggerKey}`;
}

/**
 * Drop the first-seen time of every flight the model no longer carries, so a long-lived floor's
 * ledger holds only live flights. Not on fade: a faded flight still in the model would be
 * first seen again on the next render and fly twice.
 */
function forgetAbsentFlyers(clock: HiveClockValue, liveFlights: readonly HiveArtifactFlight[]): void {
  const live = new Set(liveFlights.map(flyerKey));
  for (const key of clock.ledgerKeys()) {
    if (key.startsWith(FLYER_KEY_PREFIX) && !live.has(key)) clock.forget(key);
  }
}

/**
 * The office floor: CSS-only, so no WebGL context is created on the critical
 * path and a failed or slow GPU init cannot hang the page. (The claim moved
 * here from the per-ticket panel `lg-hive-workplace-900` deleted.)
 *
 * Everything that moves is drawn from the injected clock (`HiveClockProvider`), so the floor
 * at a given instant is a function of the model and that instant.
 */
export function HiveCssFloor({
  model,
  speedMultiplier = 1,
  bundle = HIVE_SPRITE_BUNDLE,
  dimmed = false,
  onActivateBody,
  debug: forceDebug = false,
}: HiveCssFloorProps) {
  const clock = useHiveClock();
  const [, setExpiryTick] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  // Characters currently on the floor as crew bodies; statics with the same
  // face step aside so the cast never appears twice at once.
  const charactersOnFloor = useMemo(
    () => new Set(model.agents.map((a) => a.character).filter(Boolean)),
    [model.agents],
  );
  const liveAgentIds = useMemo(() => new Set(model.agents.map((a) => a.id)), [model.agents]);
  // Calibration overlay for the walk grid + hand-placed positions. Off by default;
  // enable with ?hiveDebug in the URL, or toggle with Alt+G (handy in the desktop app).
  const [debugToggle, setDebug] = useState(
    () => typeof window !== "undefined" && new URLSearchParams(window.location.search).has("hiveDebug"),
  );
  const debug = forceDebug || debugToggle;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!e.altKey || (e.key !== "g" && e.key !== "G")) return;
      // Closing with focus in the Sprites panel would drop it to <body> (D10).
      const panel = rootRef.current?.querySelector(".hive-sprite-panel");
      if (panel?.contains(document.activeElement)) rootRef.current?.focus();
      setDebug((d) => !d);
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
    bundle,
    // Both the frame a body draws AND where it stands are pure functions of scene
    // time, which is what makes a hidden tab and a refetch free (criteria 4 and 7).
    // The whole clock, not just `sceneNow`: the walks live in its ledger so they
    // outlive this floor (lg-hive-office-3540). It is memoised once per provider, so
    // this is a stable reference and the loop is not rebuilt.
    clock,
  });
  // One node, two readers: the motion loop writes body positions into it, and
  // Alt+G returns focus to it when the Sprites panel closes (D10).
  const registerScene = useCallback(
    (element: HTMLDivElement | null) => {
      rootRef.current = element;
      motion.registerScene(element);
    },
    [motion.registerScene],
  );
  const sprites = useMemo(() => resolveSkinSprites(model.skin, bundle), [model.skin, bundle]);
  const legacyCount = Object.values(sprites.character).filter((s) => s?.kind === "legacy").length;
  // What the Sprites panel reports (D6): this floor is drawing named characters. A skin that
  // declares a cast but resolves none — officeplace, until blob-sprite-studio-227's bundle
  // lands — draws every agent as its role portrait and the panel says so. Not gated on
  // `legacyCount === 0`, which cannot tell that apart from "the bundle covers everyone".
  const drawsNamedCast = sprites.hasNamedCast && Object.keys(sprites.character).length > 0;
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

  // A flight flies once, from the scene time it was first seen; the ledger outlives a remount.
  const sceneNow = clock.sceneNow();
  const liveFlights = hasScenery ? [] : model.flights;
  forgetAbsentFlyers(clock, liveFlights);
  const flyers = liveFlights.flatMap((flight) => {
    const elapsedMs = (sceneNow - clock.firstSeen(flyerKey(flight), sceneNow)) / speedMultiplier;
    return elapsedMs < flyerFadeMs ? [{ flight, elapsedMs }] : [];
  });
  const nextExpiryMs = flyers.length > 0 ? Math.min(...flyers.map((f) => flyerFadeMs - f.elapsedMs)) : null;
  useEffect(() => {
    if (nextExpiryMs === null) return undefined;
    // A scheduler, not a clock read: the re-render it causes asks the clock what has expired.
    const timer = window.setTimeout(() => setExpiryTick((n) => n + 1), Math.max(16, Math.ceil(nextExpiryMs)));
    return () => window.clearTimeout(timer);
  });

  const hq = tilePercent(layout.stationPositions.planner_hq, map);
  const wait = tilePercent(layout.waitingPosition, map);
  const errorEvent = model.events.find((e) => e.kind === "error");
  const floorStyle = {
    ...floorBackgroundStyle(sprites.floor, sprites.scenery),
    ...motionStyle,
  };

  return (
    <div
      ref={registerScene}
      tabIndex={-1}
      data-testid="machine-floor-scene"
      data-frame-samples={debug ? String(motion.readings?.frameP50 ?? "") : undefined}
      className={`hive-css hive-css--${model.skin}${hasScenery ? " hive-css--scenery" : sprites.floor ? " hive-css--has-floor" : ""}${hasRooms ? " hive-css--rooms" : ""}${dimmed ? " hive-css--stale" : ""}`}
      style={floorStyle}
      aria-label={`${model.floorTitle} simulation`}
    >
      {drawFloorPlan ? (
        <HiveCssRooms rooms={layout.rooms} doors={layout.doors} map={map} />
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
                <HiveSprite
                  spriteKey={station.id}
                  sprite={{ kind: "legacy", url: sprites.station[station.id] }}
                  fallbackText=""
                  className="hive-css__station-sprite"
                  alt={station.label}
                />
              )}
              {errored ? (
                <div className="hive-css__station-error">
                  {/* No icon, no element: HiveSprite's last branch would emit an empty
                      20x20 badge div — a dead gap in the pill (D3). The label already
                      carries what the icon's alt said. */}
                  {sprites.event.error ? (
                    <HiveSprite
                      spriteKey="event:error"
                      sprite={{ kind: "legacy", url: sprites.event.error }}
                      fallbackText=""
                      className="hive-css__event-badge"
                      alt={errorEvent.label}
                    />
                  ) : null}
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
          <HiveSprite
            spriteKey="planner_hq"
            sprite={{ kind: "legacy", url: sprites.station.planner_hq }}
            fallbackText=""
            className="hive-css__god-icon"
            alt={model.orchestratorLabel}
          />
        )}
      </div>

      {model.receptionist && !charactersOnFloor.has(model.receptionist.character) ? (
        <div
          className="hive-css__resident"
          data-testid="hive-receptionist"
          style={tilePercent(model.receptionist, map)}
          title={model.receptionist.label}
        >
          <HiveSprite
            spriteKey={model.receptionist.character}
            sprite={withGenericFallback(sprites.character[model.receptionist.character], sprites.agent.worker)}
            fallbackText={model.receptionist.label}
            className="hive-css__resident-sprite"
            alt={model.receptionist.label}
          />
        </div>
      ) : null}

      {/* The MDR four at their desks. A static hides while its character is out
          on the floor as a crew body, so the same face never appears twice. */}
      {layout.mdrStaff
        .filter((staff) => !charactersOnFloor.has(staff.character))
        .map((staff) => (
          <div
            key={staff.id}
            className="hive-css__resident"
            data-testid={`hive-mdr-${staff.id}`}
            style={tilePercent(staff, map)}
            title={staff.label}
          >
            <HiveSprite
              spriteKey={staff.character}
              sprite={withGenericFallback(sprites.character[staff.character], sprites.agent.tester)}
              fallbackText={staff.label}
              className="hive-css__resident-sprite"
              alt={staff.label}
            />
          </div>
        ))}

      {model.waitingProp.visible && !hasScenery ? (
        <div className="hive-css__waiting" style={wait} title={model.waitingProp.label}>
          <div className="hive-css__waiting-label hive-css__nameplate">{model.waitingProp.label}</div>
          <HiveSprite
            spriteKey="event:waiting"
            sprite={{ kind: "legacy", url: sprites.event.waiting }}
            fallbackText=""
            className="hive-css__waiting-sprite"
            alt={model.waitingProp.label}
          />
        </div>
      ) : null}

      {/* `departing` is published state, so it trails the layout effect by one render:
          a run that comes back before its character reached the door is in BOTH lists
          for that render, and React warns about the duplicate `key`. The live feed
          wins — it carries the fresher agent — and the next render drops the stale
          entry on its own. */}
      {[...model.agents, ...motion.departing.filter((agent) => !liveAgentIds.has(agent.id))].map((agent) => (
        <HiveCssAgent
          key={agent.id}
          agent={agent}
          phase={motion.phases[agent.id] ?? null}
          facing={motion.facing[agent.id] ?? HIVE_INITIAL_FACING}
          drawnAnimation={motion.drawnAnimations[agent.id] ?? null}
          onActivate={onActivateBody}
          registerBody={motion.registerBody}
          registerCell={motion.registerCell}
          pose={motion.poses[agent.id] ?? null}
          avatar={withGenericFallback(
            agent.character ? sprites.character[agent.character] : undefined,
            sprites.agent[agent.cast],
          )}
          avatarFallback={agent.name.slice(0, 2)}
        />
      ))}

      <div className="hive-css__flyers" aria-hidden>
        {flyers.map(({ flight, elapsedMs }) => {
          const art = sprites.artifact[flight.kind];
          return (
            <div
              // A new delay is a new element: changing a running animation's delay would skip it ahead.
              key={`${flight.triggerKey}@${elapsedMs}`}
              className={`hive-css__flyer hive-css__flyer--${flight.kind}`}
              title={flight.label}
              style={
                {
                  "--hive-flyer-from": tileTranslate(flight.from, map),
                  "--hive-flyer-to": tileTranslate(flight.to, map),
                  animationDelay: `${-elapsedMs}ms`,
                } as CSSProperties
              }
            >
              {art ? <img className="hive-css__flyer-img" src={art} alt={flight.label} draggable={false} /> : null}
            </div>
          );
        })}
      </div>

      {debug ? <HiveDebugOverlay layout={layout} /> : null}
      {debug ? (
        <HiveSpritePanel
          bundle={bundle}
          legacyCount={legacyCount}
          drawsNamedCast={drawsNamedCast}
        />
      ) : null}
      {motion.readings ? <HiveFloorReadings readings={motion.readings} /> : null}
    </div>
  );
}
