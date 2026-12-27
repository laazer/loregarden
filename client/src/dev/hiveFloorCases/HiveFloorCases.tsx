/**
 * The dev floor case page: every mapped state in every direction, recordable now.
 *
 * `lg-hive-office-2783`, design decision D13. Nothing on the live floor can draw a
 * bundle sprite at this commit — `bundleData.ts` exports no bundle AND
 * `worldModel.ts` sets `character: null` on every body, two independent reasons
 * (spec R10) — so this page, driven by the vendored contract example, is the only
 * surface on which criteria 1, 2, 5, 6 and 7 are observable, and it is where
 * criterion 5's frameP95 evidence is read from.
 *
 * A real `<table>`, because "does every state draw right in every direction" is a
 * comparison across two axes. Held rather than free-running by default: a floor
 * playing on load makes the checker wait for the right moment to see each cell.
 */

import { useEffect, useRef, useState, type ReactNode } from "react";

import { HiveClockProvider } from "../../components/dashboard/hive/HiveClock";
import { HiveCssFloor } from "../../components/dashboard/hive/HiveCssFloor";
import { Button } from "../../components/ui/Button";
import { usePrefersReducedMotion } from "../../hooks/usePrefersReducedMotion";
import { BODY_ANIMATION, resolveBodyAnimation } from "../../lib/hive/bodyAnimation";
import { DIRECTION_ORDER } from "../../lib/hive/spriteBundle/fallback";
import { buildHiveWorld, type HiveAgentMotion } from "../../lib/hive/worldModel";
import { runBodies } from "../../test/hiveRunBodies";
import { CaseBody, NO_CHARACTER_COPY } from "./CaseBody";
import {
  CASE_BUNDLE,
  CASE_BUNDLE_STEPPING,
  CASE_CHARACTER,
  EXAMPLE_MANIFEST_HREF,
} from "./exampleBundle";
import "./HiveFloorCases.css";

/** 2 above the measured all-time peak of 13 concurrent runs: a headroom ceiling (D4). */
const VOLUME_BODIES = 15;

/**
 * Every member of the union, with the state name capitalised in the heading. Not
 * cosmetic: a row heading that read `walking` would make the word the row's animation
 * name is a prefix of, and the readout's `walk` would stop being findable on its own.
 */
const STATES: readonly { motion: HiveAgentMotion; label: string }[] = [
  { motion: "idle", label: "Idle" },
  { motion: "walking", label: "Walking" },
  { motion: "working", label: "Working" },
  { motion: "waiting", label: "Waiting" },
  { motion: "success", label: "Success" },
  { motion: "ghost", label: "Ghost" },
];

const SECTIONS: readonly { id: string; title: string }[] = [
  { id: "case-states", title: "Every mapped state, in every direction" },
  { id: "case-empty", title: "A body the bundle does not cover" },
  { id: "case-volume", title: `${VOLUME_BODIES} bodies, with the debug readings on` },
];

/** The frame counts a state resolves to across the four directions, as a range. */
function frameSpan(motion: HiveAgentMotion): string {
  const counts = DIRECTION_ORDER.map(
    (direction) =>
      resolveBodyAnimation(CASE_BUNDLE, CASE_CHARACTER, motion, direction)?.frames.length ?? 0,
  );
  const low = Math.min(...counts);
  const high = Math.max(...counts);
  return low === high ? `${low}` : `${low}–${high}`;
}

/** The per-frame cadence, rounded, across the four directions. */
function cadenceText(motion: HiveAgentMotion): string {
  const each = new Set(
    DIRECTION_ORDER.flatMap(
      (direction) =>
        resolveBodyAnimation(CASE_BUNDLE, CASE_CHARACTER, motion, direction)?.durations ?? [],
    ).map((ms) => Math.round(ms)),
  );
  const list = [...each].sort((a, b) => a - b);
  const span = list.length > 1 ? `${list[0]}–${list[list.length - 1]}` : `${list[0] ?? 0}`;
  return BODY_ANIMATION[motion].animation === "walk"
    ? `${span} ms a frame — one stride a cycle, derived from the office's one speed value`
    : `${span} ms a frame, as the artist authored it`;
}

function StateRow({ motion, label }: { motion: HiveAgentMotion; label: string }) {
  const reducedMotion = usePrefersReducedMotion();
  const entry = BODY_ANIMATION[motion];
  const [playing, setPlaying] = useState(false);
  const elapsedMs = useCaseElapsed(playing && !reducedMotion);

  return (
    <tr aria-label={label}>
      <th scope="row">{label}</th>
      {DIRECTION_ORDER.map((direction) => (
        <td key={direction} data-case-cell={`${motion}:${direction}`}>
          <CaseBody
            bundle={CASE_BUNDLE}
            character={CASE_CHARACTER}
            motion={motion}
            direction={direction}
            elapsedMs={elapsedMs}
          />
        </td>
      ))}
      <td>
        <dl data-case-readout={motion} className="hive-floor-cases__readout">
          <dt>Animation</dt>
          <dd>
            <code>{entry.animation}</code>
          </dd>
          <dt>Playback</dt>
          <dd>{entry.steps ? "steps" : "holds frame 0"}</dd>
          <dt>Frames</dt>
          <dd>{`${frameSpan(motion)} across the four directions`}</dd>
          <dt>Cadence</dt>
          <dd>{cadenceText(motion)}</dd>
        </dl>
        <div className="hive-floor-cases__controls">
          <Button
            variant="secondary"
            compact
            aria-pressed={playing}
            disabled={!entry.steps}
            onClick={() => setPlaying((on) => !on)}
          >
            {playing ? `Hold ${label}` : `Play ${label}`}
          </Button>
          <Button variant="secondary" compact onClick={() => setPlaying(false)}>
            {`Replay ${label}`}
          </Button>
        </div>
        <p className="hive-floor-cases__held">
          {playing ? "Playing" : `Holding — scene time paused at ${Math.round(elapsedMs)} ms`}
        </p>
      </td>
    </tr>
  );
}

/**
 * Scene ms for one row, advanced only while it plays. No loop at all while held or
 * under reduced motion, which is `motion_v1.md`'s rule and D10's: a reader who asked
 * for less motion gets frame 0 of each mapped animation and no scheduled frame.
 */
function useCaseElapsed(playing: boolean): number {
  const [elapsedMs, setElapsedMs] = useState(0);
  const startedAt = useRef<number | null>(null);
  useEffect(() => {
    if (!playing) {
      startedAt.current = null;
      setElapsedMs(0);
      return undefined;
    }
    let handle = 0;
    const tick = (now: number) => {
      startedAt.current ??= now;
      setElapsedMs(now - startedAt.current);
      handle = requestAnimationFrame(tick);
    };
    handle = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(handle);
  }, [playing]);
  return elapsedMs;
}

function VolumeCase(): ReactNode {
  const model = buildHiveWorld(runBodies(VOLUME_BODIES), { skin: "officeplace" });
  const peopled = {
    ...model,
    agents: model.agents.map((agent) => ({ ...agent, character: CASE_CHARACTER })),
  };
  return (
    <div data-case-cell={`volume:${VOLUME_BODIES}`} className="hive-floor-cases__volume">
      <HiveClockProvider speedMultiplier={1} timelineKey="floor-cases-volume">
        <HiveCssFloor model={peopled} bundle={CASE_BUNDLE_STEPPING} debug />
      </HiveClockProvider>
    </div>
  );
}

export function HiveFloorCases(): ReactNode {
  return (
    <main className="hive-floor-cases">
      <header className="hive-floor-cases__top">
        <h1>Hive floor cases</h1>
        <p className="hive-floor-cases__lede">
          Every mapped state drawn from the vendored contract example, held so each cell can be
          read. No server requests.
        </p>
        <a href={EXAMPLE_MANIFEST_HREF} target="_blank" rel="noopener">
          Open the injected manifest
        </a>
      </header>

      <nav aria-label="Cases">
        <ol className="hive-floor-cases__index">
          {SECTIONS.map((section) => (
            <li key={section.id}>
              <a href={`#${section.id}`}>{section.title}</a>
            </li>
          ))}
        </ol>
      </nav>

      <section aria-labelledby="case-states">
        <h2 id="case-states" data-case-heading tabIndex={-1}>
          {SECTIONS[0]!.title}
        </h2>
        <table className="hive-floor-cases__table">
          <caption>
            State by direction. Each cell names what the bundle had to substitute to draw it.
          </caption>
          <thead>
            <tr>
              <th scope="col">State</th>
              {DIRECTION_ORDER.map((direction) => (
                <th key={direction} scope="col">
                  {direction}
                </th>
              ))}
              <th scope="col">Readout</th>
            </tr>
          </thead>
          <tbody>
            {STATES.map((state) => (
              <StateRow key={state.motion} motion={state.motion} label={state.label} />
            ))}
          </tbody>
        </table>
      </section>

      <section aria-labelledby="case-empty">
        <h2 id="case-empty" data-case-heading tabIndex={-1}>
          {SECTIONS[1]!.title}
        </h2>
        <p className="hive-floor-cases__empty">{NO_CHARACTER_COPY}</p>
      </section>

      <section aria-labelledby="case-volume">
        <h2 id="case-volume" data-case-heading tabIndex={-1}>
          {SECTIONS[2]!.title}
        </h2>
        <p className="hive-floor-cases__lede">
          {`Read frame p95 below: '60 fps' here is a frame BUDGET of p95 ≤ 16.7 ms, the rAF interval the floor already samples — not the 60 fps interaction tier. ${VOLUME_BODIES} is 2 above the measured all-time peak of 13 concurrent runs, so it is a headroom ceiling rather than the design centre.`}
        </p>
        <VolumeCase />
      </section>
    </main>
  );
}
