import { useEffect, useId, useMemo, useRef, useState } from "react";

import type { LogLine } from "../../../api/runLogTypes";
import { FLIGHT_MS, REACT_MS, shownBeats, type Beat } from "../../../lib/hive/actBeats";
import { FEED_ROWS, agentDisplayName, buildAgentMap, type MapAttempt } from "../../../lib/hive/agentMap";
import { buildToolActs, type ToolAct, type ToolActsModel } from "../../../lib/hive/toolActs";
import { Button } from "../../ui/Button";
import "./HiveAgentMap.css";
import { useHiveClock, type HiveClockValue } from "./HiveClock";
import { HiveMapPicture, type MapPulse } from "./HiveMapPicture";
import {
  STATE_MARK,
  STATUS_NOW_LINE,
  inWords,
  initials,
  isRingPlace,
  placeLabel,
  unknownActivity,
} from "./hiveMapText";

const EMPTY_LINES: readonly LogLine[] = [];
/** The ledger prefix every act's motion anchor is filed under, as flyers use `flyer:`. */
const ANCHOR_PREFIX = "actbeat|";
/**
 * The ledger prefix a run's FIRST observed log tail is filed under: the ids of the acts that
 * log already held. A deliberately different prefix, because it is not an anchor and AC9's
 * "no `actbeat|` key for an act no longer live" is a statement about anchors alone.
 */
const HISTORY_PREFIX = "actseen|";
/**
 * The anchor an act the map arrived to is filed under: every elapsed time measured from it is
 * infinite, so no window of its envelope is ever open. History, not news.
 */
const BEFORE_THE_MAP = Number.NEGATIVE_INFINITY;
/** The tail the server keeps, which is what a collapsed act's count is a count of. */
const LOG_TAIL_LINES = 1000;

/** One run as the map reads it: the ledger's facts plus its log as last polled. */
export interface HiveRunInput extends MapAttempt {
  adapter: string;
  callLinesExpected: boolean;
  startedAt: string | null;
  lines: readonly LogLine[];
  logPending: boolean;
  logFailed: boolean;
}

export interface HiveRunsMapProps {
  runs: readonly HiveRunInput[];
  onOpenRun: (runId: string) => void;
  /** Each run's act model, in `runs` order, as the view computed it. */
  onModels?: (models: readonly ToolActsModel[]) => void;
}

/** The act model one run's inputs produced, kept until those inputs change. */
interface ActsEntry {
  run: HiveRunInput;
  acts: ToolActsModel;
}

/** Whether `buildToolActs` would read anything different from `b` than from `a`. */
function sameActInputs(a: HiveRunInput, b: HiveRunInput): boolean {
  return (
    a.lines === b.lines &&
    a.status === b.status &&
    a.adapter === b.adapter &&
    a.callLinesExpected === b.callLinesExpected &&
    a.startedAt === b.startedAt &&
    a.agentId === b.agentId &&
    a.runCode === b.runCode &&
    a.stageKey === b.stageKey
  );
}

/**
 * The map itself, fed runs rather than fetching them: every run's acts, the picture, the agent
 * rows and the feed. `HiveAgentMap` feeds it the ticket's polled ledger and logs; the scene
 * gallery feeds it recorded logs. Either way this is the only place a run's acts are built.
 *
 * Acts are rebuilt only when a run's own inputs change, never because the caller handed over a
 * fresh `runs` array: each rebuild reads the act shown last time as `prevShownId`, so a rebuild
 * with nothing new would end a failure's dwell (R3) one render after it began.
 */
export function HiveRunsMap({ runs, onOpenRun, onModels }: HiveRunsMapProps) {
  const clock = useHiveClock();
  const headingId = useId();
  const agentsHeadingId = `${headingId}-agents`;
  const feedHeadingId = `${headingId}-feed`;
  const [failedOnly, setFailedOnly] = useState(false);

  const shownRef = useRef<Record<string, string>>({});
  const actsRef = useRef<Map<string, ActsEntry>>(new Map());
  const views = useMemo(() => {
    const previous = actsRef.current;
    const next = new Map<string, ActsEntry>();
    const built = runs.map((run): RunView => {
      const cached = previous.get(run.runId);
      const acts =
        cached && sameActInputs(cached.run, run)
          ? cached.acts
          : buildToolActs(run, clock.now(), shownRef.current[run.runId] ?? null);
      next.set(run.runId, { run, acts });
      return {
        runId: run.runId,
        runCode: run.runCode,
        name: agentDisplayName(run.agentId),
        stageKey: run.stageKey,
        status: run.status,
        adapter: run.adapter,
        logPending: run.logPending,
        logFailed: run.logFailed,
        acts,
      };
    });
    actsRef.current = next;
    return built;
  }, [runs, clock]);

  const onModelsRef = useRef(onModels);
  useEffect(() => {
    onModelsRef.current = onModels;
  }, [onModels]);

  // The act each run showed last poll, which is how the model measures a dwell without a clock.
  useEffect(() => {
    for (const view of views) {
      if (view.acts.shown !== null) shownRef.current[view.runId] = view.acts.shown.id;
    }
    onModelsRef.current?.(views.map((view) => view.acts));
  }, [views]);

  const model = useMemo(
    () =>
      buildAgentMap(
        // The ledger is the authority on status; a log polled a moment earlier may lag it. A
        // run whose tool calls are not observable contributes no lines: a spoke for it would
        // claim a journey the log cannot show, and its thinking is not a visit to a station.
        runs.map((run, i) => ({
          ...run,
          lines: views[i]?.acts.activity === "unknown" ? EMPTY_LINES : run.lines,
        })),
      ),
    [runs, views],
  );

  // Newest first, across every run on the map. Acts are absolutised against each run's own
  // `started_at`, which is the only comparable clock a log line has — and a log line's clock is
  // only accurate to the second, with 40 of this run's calls inside one of them. So the sort is
  // ascending and then reversed, which a stable sort turns into "newest first, and within one
  // second the newest line first"; sorting descending would stand each tied group on its head.
  const acts = useMemo(
    () =>
      views
        .flatMap((view) => view.acts.acts)
        .sort((a, b) => a.lastAtMs - b.lastAtMs)
        .reverse(),
    [views],
  );
  const failedActs = acts.filter((act) => act.state === "failed");
  const pulses = usePulses(views, clock);
  const failedLogs = views.filter((view) => view.logFailed);
  const unknownRuns = views.filter((view) => !view.logPending && view.acts.activity === "unknown");

  const showToggle = failedActs.length > 0;
  // At most FEED_ROWS focusable rows in this section, the toggle counted: the feed answers
  // "when, and in what order?" at a fixed keyboard cost, and is never allowed to become a log.
  const rows = (failedOnly ? failedActs : acts).slice(0, FEED_ROWS - (showToggle ? 1 : 0));

  return (
    <div className="hive-map">
      <div className="hive-map__stage">
        <HiveMapPicture model={model} pulses={pulses} unknownRuns={unknownRuns.length} />
      </div>
      <aside className="hive-map__side">
        <section aria-labelledby={agentsHeadingId}>
          <h3 id={agentsHeadingId} className="hive-map__heading">
            {model.anyActive ? `At work · ${model.agents.filter((a) => a.active).length}` : "Last run"}
          </h3>
          <ul className="hive-map__agents">
            {views.map((view) => (
              <li key={view.runId}>
                <AgentRow view={view} onOpen={() => onOpenRun(view.runId)} />
              </li>
            ))}
          </ul>
          {failedLogs.map((view) => (
            <p className="hive-map__warn" role="status" key={view.runId}>
              {`Couldn't load ${view.runCode}'s log — its activity is unknown, not idle. Retrying every 2 seconds.`}
            </p>
          ))}
        </section>
        <section aria-labelledby={feedHeadingId}>
          <h3 id={feedHeadingId} className="hive-map__heading">
            Latest calls
          </h3>
          {showToggle ? (
            <Button
              variant="plain"
              compact
              className="hive-map__filter"
              aria-pressed={failedOnly}
              onClick={() => setFailedOnly((on) => !on)}
            >
              {`Failed only (${failedActs.length})`}
            </Button>
          ) : null}
          {failedOnly ? (
            <p className="hive-map__filter-status" role="status">
              {`Showing ${failedActs.length} failed acts of ${acts.length}`}
            </p>
          ) : null}
          {rows.length === 0 ? (
            <FeedEmpty unknownAdapters={unknownRuns.map((view) => view.adapter)} allUnknown={unknownRuns.length === views.length} />
          ) : (
            <ol className="hive-map__feed" aria-live="polite">
              {rows.map((act) => (
                <li key={act.id}>
                  <FeedRow act={act} onOpen={() => onOpenRun(act.runId)} />
                </li>
              ))}
            </ol>
          )}
        </section>
      </aside>
    </div>
  );
}

/** One run as the side lists read it: the ledger's facts, plus what its own log says. */
interface RunView {
  runId: string;
  runCode: string;
  name: string;
  stageKey: string;
  status: string;
  adapter: string;
  logPending: boolean;
  logFailed: boolean;
  acts: ToolActsModel;
}

/**
 * Which acts are mid-motion, read from their beats at the injected clock.
 *
 * A beat's `at` is in the act's own LOG-derived base — `HH:MM:SS` anchored on `started_at`'s
 * midnight, or the epoch for the 1,449 runs that have no `started_at` — so it is never
 * compared with the clock. The act is ANCHORED instead, at the time it was first seen, and
 * what is drawn is a function of how far the clock has moved since. That is what makes a
 * throttled tab self-correct: a clock past the whole envelope draws nothing, rather than
 * draining a queue of stranded timers.
 *
 * The anchor is WALL time (`clock.now()`), not scene time, and this is the one place on the
 * Hive that differs from the floor. What the presence windows gate is a CSS keyframe, and
 * `--hive-map-pulse-ms` runs for 900 ms of REAL time whatever the scene speed; measuring the
 * windows in scene ms would pull the line off the spoke a quarter of the way across at 4x,
 * and the provider carrying that speed sits above the view switch, so a map opened after the
 * office floor was left fast inherits it (HiveSimulationPanel.tsx:189, uiStore `hiveSpeedIndex`).
 * Scene time also STOPS while the tab is hidden (HiveClock.tsx re-rates to 0), so a flight
 * interrupted by switching tabs would still be open ten minutes later and replay on return —
 * the stranded pulse this ticket exists to remove (AC9, D6). Real time is what both the
 * keyframe and the operator are on. The map is not speed-scaled, and this keeps it that way.
 */
function usePulses(views: readonly RunView[], clock: HiveClockValue): MapPulse[] {
  const [, setFrame] = useState(0);
  const now = clock.now();

  forgetSpentKeys(clock, views);
  // Every run's own history, recorded whether or not it has an act to draw this render: a run
  // whose log has not arrived yet shows nothing, and that silence is exactly when the tail it
  // is about to receive must be marked as history.
  const history = recordArrivedTails(clock, views);

  // One act per run at most (toolActs R3), and one pulse per act — never one per call: a
  // 40-call burst at one place is one journey. A desk act flies nothing; the desk is where
  // the agent already sits.
  const live = views.flatMap((view) => {
    const shown = shownBeats(view.acts);
    return shown === null || !isRingPlace(shown.act.place) ? [] : [{ view, shown }];
  });

  const drawn: MapPulse[] = [];
  const boundaries: number[] = [];
  for (const { view, shown } of live) {
    const init = history.get(view.runId)?.has(shown.act.id) ?? true ? BEFORE_THE_MAP : now;
    const since = now - clock.firstSeen(ANCHOR_PREFIX + shown.act.id, init);
    const windows = presenceWindows(shown.beats);
    for (const [from, until] of windows) if (since < until) boundaries.push(since < from ? from - since : until - since);
    const flying = windows[0] !== undefined && since >= windows[0][0] && since < windows[0][1];
    const reacting = windows[1] !== undefined && since >= windows[1][0] && since < windows[1][1];
    if (flying || reacting) drawn.push({ act: shown.act, landed: reacting });
  }

  // A scheduler, not a clock read: the re-render it causes asks the clock what is still drawn.
  const nextMs = boundaries.length > 0 ? Math.min(...boundaries) : null;
  useEffect(() => {
    if (nextMs === null) return undefined;
    const timer = window.setTimeout(() => setFrame((n) => n + 1), Math.max(16, Math.ceil(nextMs)));
    return () => window.clearTimeout(timer);
  });

  return drawn;
}

/**
 * Each run's history: the acts its FIRST non-pending log tail already held, which are not news
 * however newly the view learned of them. A run still loading has no history yet and nothing
 * of it is news either — the tail it is about to receive is the one being waited for.
 *
 * Keyed on the run's own log, never on a render count. The map's first render carries no lines
 * at all — `HiveAgentMap` reads `r.data?.lines ?? EMPTY_LINES` while the run-log query is
 * pending — so a render counter flips to "everything from here is news" before any tail has
 * arrived, and the whole tail then flies as though it had just happened. Recorded in the
 * ledger, which outlives a remount exactly as a flyer's first-seen time does.
 */
function recordArrivedTails(clock: HiveClockValue, views: readonly RunView[]): Map<string, Set<string>> {
  const history = new Map<string, Set<string>>();
  for (const view of views) {
    if (view.logPending) continue;
    history.set(view.runId, clock.recall(HISTORY_PREFIX + view.runId, () => new Set(view.acts.acts.map((a) => a.id))));
  }
  return history;
}

/**
 * The offsets from an act's `walk-in` over which something is on screen: the flight, from
 * walk-in to arrive, and a failed act's landed tint, from its reaction for `REACT_MS`. The
 * work phase draws nothing — the station's own busy ring already says a call is open, and it
 * stays model-driven so a live call is never blinked dark (design D2, answer (a)).
 */
function presenceWindows(list: readonly Beat[]): [number, number][] {
  const start = list[0];
  if (start === undefined) return [];
  const windows: [number, number][] = [];
  if (list.some((beat) => beat.beat === "arrive")) windows.push([0, FLIGHT_MS]);
  const react = list.find((beat) => beat.beat === "react");
  if (react !== undefined) {
    const at = react.at - start.at;
    // Index 1 is always the reaction, so an act with no flight left to draw cannot shift it.
    if (windows.length === 0) windows.push([0, 0]);
    windows.push([at, at + REACT_MS]);
  }
  return windows;
}

/**
 * Drop every ledger key belonging to an act, or a run, the map no longer carries.
 *
 * An anchor is forgotten on the act's ABSENCE FROM THE RUN'S ACT LIST, as `HiveCssFloor`
 * forgets a flyer absent from the model — never on "is it the shown act this instant". That
 * distinction is the whole defect: `shownBeats` returns null for any non-active phase, and a
 * run returning from `awaiting_permission` to `running` is routine (a person approves at their
 * own pace), so forgetting on absence-from-shown would re-anchor a spent act at every approval
 * and fly it again. An ENDED run is different: nothing on it is live, so its keys go (AC9).
 */
function forgetSpentKeys(clock: HiveClockValue, views: readonly RunView[]): void {
  const liveActs = new Set<string>();
  const liveRuns = new Set<string>();
  for (const view of views) {
    if (view.acts.phase === "ended") continue;
    liveRuns.add(HISTORY_PREFIX + view.runId);
    for (const act of view.acts.acts) liveActs.add(ANCHOR_PREFIX + act.id);
  }
  for (const key of clock.ledgerKeys()) {
    if (key.startsWith(ANCHOR_PREFIX) && !liveActs.has(key)) clock.forget(key);
    if (key.startsWith(HISTORY_PREFIX) && !liveRuns.has(key)) clock.forget(key);
  }
}

/**
 * What this run is doing, in one line.
 *
 * Observability comes first: a run whose calls cannot be seen is never described as idle,
 * whatever its status. Then the run's own status, which wins over any act with no dwell. Only
 * a run still at work shows what it is doing.
 */
function nowLine(view: RunView): string {
  if (view.logPending) return "loading activity…";
  if (view.logFailed) return "activity unknown — its log could not be loaded";
  if (view.acts.activity === "unknown") return unknownActivity(view.adapter);
  if (view.acts.activity === "no-calls-yet") return "no calls yet";
  const status = STATUS_NOW_LINE[view.status.toLowerCase()];
  if (view.acts.phase !== "active") return status ?? `✕ ${view.status}`;
  const shown = view.acts.shown;
  return shown === null ? "no calls yet" : `${STATE_MARK[shown.state]} ${placeLabel(shown.place)} — ${shown.label}`;
}

function AgentRow({ view, onOpen }: { view: RunView; onOpen: () => void }) {
  const now = nowLine(view);
  const calls = view.acts.acts.reduce((total, act) => total + act.callsInLog, 0);
  const failures = view.acts.acts.filter((act) => act.state === "failed").length;
  // One source for "still at work": the act model, which read the same status.
  const active = view.acts.phase !== "ended";
  const busy = active && view.acts.shown?.state === "running";
  // An unknown run's meta ends on its separator and the now-line below finishes the sentence:
  // the row reads "review · succeeded · activity unknown — the cursor adapter does not log tool
  // calls" as one statement, in place of the "· N calls" a run with observable calls gets. Two
  // copies of "activity unknown" in one row would be the same nothing said twice.
  const meta = view.logPending
    ? `${view.stageKey} · ${view.status}`
    : view.acts.activity === "unknown"
      ? `${view.stageKey} · ${view.status} · `
      : `${view.stageKey} · ${view.status} · ${calls} calls${failures > 0 ? ` · ${failures} failed` : ""}`;

  return (
    <Button
      variant="plain"
      className={`hive-map__agent-row${active ? " is-active" : ""}`}
      onClick={onOpen}
      aria-busy={busy ? true : undefined}
      aria-label={`Open ${view.name}'s log (${view.runCode}). ${view.stageKey}, ${inWords(now)}`}
    >
      <span className="hive-map__agent-name">
        <span className="hive-map__agent-initials" aria-hidden>
          {initials(view.name)}
        </span>
        {view.name}
      </span>
      <span className="hive-map__agent-meta">{meta}</span>
      <span className="hive-map__agent-now">{now}</span>
    </Button>
  );
}

function FeedRow({ act, onOpen }: { act: ToolAct; onOpen: () => void }) {
  const where = placeLabel(act.place);
  const more = act.callsInLog - 1;
  return (
    <Button
      variant="plain"
      className={`hive-map__feed-row hive-map__feed-row--${act.state}`}
      onClick={onOpen}
      aria-busy={act.state === "running" ? true : undefined}
      aria-label={`${agentDisplayName(act.agentId)}: ${where}, ${act.label}, ${act.state}. Open its log`}
    >
      <span className="hive-map__feed-mark" aria-hidden>
        {STATE_MARK[act.state]}
      </span>
      <span className="hive-map__feed-time">{act.time}</span>
      <span className={`hive-map__feed-station hive-map__feed-station--${act.place}`}>{where}</span>
      <span className="hive-map__feed-label">{act.label}</span>
      {more > 0 ? (
        <span
          className="hive-map__feed-fold"
          aria-hidden
          title={`+${more} more calls at ${where} in this act, of the log's ${LOG_TAIL_LINES} most recent lines`}
        >
          +{more}
        </span>
      ) : null}
      <span className="hive-map__feed-agent">{agentDisplayName(act.agentId)}</span>
    </Button>
  );
}

/**
 * Nothing in the feed, which is three different situations. When every run's calls are
 * unobservable the copy says so and points at the row button, because that reading is neither
 * failure nor idleness and the operator still has somewhere to go.
 */
function FeedEmpty({ unknownAdapters, allUnknown }: { unknownAdapters: readonly string[]; allUnknown: boolean }) {
  if (!allUnknown) {
    return (
      <p className="hive-map__empty">
        No tool calls logged yet. Runs from before tool calls were logged show results only.
      </p>
    );
  }
  const named = [...new Set(unknownAdapters.filter(Boolean))];
  const which =
    named.length === 0
      ? "no adapter is recorded for these runs, so nothing here can say whether they log tool calls"
      : `the ${named.join(" and ")} adapter${named.length > 1 ? "s do" : " does"} not log tool calls`;
  return (
    <p className="hive-map__empty" role="status">
      {`Nothing to show: ${which} — open a run above to read its log and see what it did.`}
    </p>
  );
}
