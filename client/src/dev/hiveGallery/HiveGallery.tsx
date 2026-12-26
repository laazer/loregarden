// used-by: client/src/dev/hiveGallery/__tests__/HiveGallery.test.tsx - dev-only entry client/hive-gallery.html
import { Component, useCallback, useEffect, useMemo, useState, type ErrorInfo, type ReactNode } from "react";

import { HiveClockProvider, useHiveClock } from "../../components/dashboard/hive/HiveClock";
import { HiveRunsMap, type HiveRunInput } from "../../components/dashboard/hive/HiveRunsMap";
import { POLL_MS, placeLabel } from "../../components/dashboard/hive/hiveMapText";
import { Button } from "../../components/ui/Button";
import type { ToolActsModel } from "../../lib/hive/toolActs";
import { wallClock, type Clock } from "../../lib/wallClock";
import { HIVE_RUN_FIXTURES, type HiveRunFixture } from "../../test/hiveRunFixtures";
import { GALLERY_CASES, type GalleryCase } from "./cases";
import "./HiveGallery.css";
import { checkCase, fixtureFile, frameAt } from "./replay";

/** How often a case reads the scene clock to see whether its next poll is due. */
const TICK_MS = 250;
/** Where the Vite dev server serves the recorded fixtures raw: same origin, never `/api` or `/ws`. */
const FIXTURE_DIR = "/src/test/fixtures/hive-runs/";

export interface HiveGalleryProps {
  /** Defaults to the wall clock. */
  clock?: Clock;
  /** Defaults to `GALLERY_CASES`. */
  cases?: readonly GalleryCase[];
}

/**
 * Every named act case on one page, each replayed from its recorded log through `HiveRunsMap`,
 * the view the live map renders. It answers "does my scene change still draw every case
 * right?": each case's readout is the act model that view computed, beside the sentence its
 * row in `cases.ts` says the final frame must show.
 */
export function HiveGallery({ clock = wallClock, cases = GALLERY_CASES }: HiveGalleryProps) {
  return (
    <main className="hive-gallery">
      <header className="hive-gallery__top">
        <h1 className="hive-gallery__title">Hive scene gallery</h1>
        <p className="hive-gallery__lede">Recorded run logs replayed through the live act path. No server requests.</p>
      </header>
      {cases.length === 0 ? (
        <p className="hive-gallery__empty">
          No cases declared. Add a row to src/dev/hiveGallery/cases.ts naming a fixture in src/test/fixtures/hive-runs/.
        </p>
      ) : (
        <>
          <nav aria-label="Cases">
            <ol className="hive-gallery__index">
              {cases.map((galleryCase) => (
                <li key={galleryCase.id}>
                  <a href={`#${headingId(galleryCase)}`}>{caseHeading(galleryCase)}</a>
                </li>
              ))}
            </ol>
          </nav>
          {cases.map((galleryCase) => (
            <CaseSection key={galleryCase.id} galleryCase={galleryCase} clock={clock} />
          ))}
        </>
      )}
    </main>
  );
}

function headingId(galleryCase: GalleryCase): string {
  return `case-${galleryCase.id}`;
}

function caseHeading(galleryCase: GalleryCase): string {
  return `${galleryCase.rule} — ${galleryCase.title}`;
}

function fixtureHref(galleryCase: GalleryCase): string {
  return `${FIXTURE_DIR}${fixtureFile(galleryCase)}`;
}

function CaseSection({ galleryCase, clock }: { galleryCase: GalleryCase; clock: Clock }) {
  const [nonce, setNonce] = useState(0);
  const replay = useCallback(() => setNonce((n) => n + 1), []);
  const fixture: HiveRunFixture | undefined = HIVE_RUN_FIXTURES[galleryCase.fixture];
  const problem = checkCase(galleryCase, fixture);
  const id = headingId(galleryCase);

  return (
    <section className="hive-gallery__case" aria-labelledby={id}>
      <h2 id={id} className="hive-gallery__case-title" tabIndex={-1}>
        {caseHeading(galleryCase)}
      </h2>
      {problem !== null || fixture === undefined ? (
        <>
          <CaseControls galleryCase={galleryCase} fixture={fixture} onReplay={replay} />
          <p className="hive-gallery__alert" role="alert">
            {problem}
          </p>
        </>
      ) : (
        <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey={`${id}-${nonce}`}>
          <CaseReplay galleryCase={galleryCase} fixture={fixture} nonce={nonce} onReplay={replay} />
        </HiveClockProvider>
      )}
    </section>
  );
}

function CaseControls({
  galleryCase,
  fixture,
  onReplay,
}: {
  galleryCase: GalleryCase;
  fixture: HiveRunFixture | undefined;
  onReplay: () => void;
}) {
  return (
    <div className="hive-gallery__controls">
      {fixture !== undefined ? (
        <a href={fixtureHref(galleryCase)} target="_blank" rel="noopener" title={fixture.run_id}>
          {`${fixtureFile(galleryCase)} · ${fixture.run_code} · lines ${galleryCase.fromLine}–${galleryCase.toLine}`}
        </a>
      ) : null}
      <Button variant="secondary" compact onClick={onReplay} aria-label={`Replay ${galleryCase.title}`}>
        Replay
      </Button>
    </div>
  );
}

/**
 * One case, replayed poll by poll on its own scene clock. The view sees a new poll only when
 * the clock crosses a poll boundary, as the live map sees a new log only when a poll returns.
 */
function CaseReplay({
  galleryCase,
  fixture,
  nonce,
  onReplay,
}: {
  galleryCase: GalleryCase;
  fixture: HiveRunFixture;
  nonce: number;
  onReplay: () => void;
}) {
  const scene = useHiveClock();
  const [start, setStart] = useState(() => scene.sceneNow());
  const [pollIndex, setPollIndex] = useState(0);
  const [model, setModel] = useState<ToolActsModel | null>(null);
  const frame = frameAt(galleryCase, fixture, pollIndex * (galleryCase.pollMs ?? POLL_MS));

  useEffect(() => {
    if (frame.final) return undefined;
    const timer = window.setInterval(() => {
      setPollIndex(frameAt(galleryCase, fixture, scene.sceneNow() - start).pollIndex);
    }, TICK_MS);
    return () => window.clearInterval(timer);
  }, [fixture, frame.final, galleryCase, scene, start]);

  const replay = () => {
    setStart(scene.sceneNow());
    setPollIndex(0);
    onReplay();
  };

  const run = useMemo(
    (): HiveRunInput => ({
      runId: fixture.run_id,
      runCode: fixture.run_code,
      agentId: fixture.agent_id,
      skillName: fixture.skill_name,
      stageKey: fixture.stage_key,
      status: frame.status,
      adapter: fixture.adapter,
      callLinesExpected: fixture.call_lines_expected,
      startedAt: fixture.started_at,
      lines: frame.lines,
      logPending: false,
      logFailed: false,
    }),
    [fixture, frame.lines, frame.status],
  );
  const runs = useMemo(() => [run], [run]);
  const href = fixtureHref(galleryCase);
  const openFixture = useCallback(() => window.open(href, "_blank", "noopener"), [href]);
  const onModels = useCallback((models: readonly ToolActsModel[]) => setModel(models[0] ?? null), []);

  return (
    <>
      <p className="hive-gallery__progress">
        {frame.final ? "Final frame · held" : `Replaying · poll ${frame.pollIndex + 1} of ${frame.pollCount}`}
      </p>
      <CaseControls galleryCase={galleryCase} fixture={fixture} onReplay={replay} />
      <div className="hive-gallery__map">
        <CaseErrorBoundary key={nonce} title={galleryCase.title}>
          <HiveRunsMap key={nonce} runs={runs} onOpenRun={openFixture} onModels={onModels} />
        </CaseErrorBoundary>
      </div>
      <dl className="hive-gallery__readout">
        <dt>Shown act</dt>
        <dd>{model === null ? "—" : model.shown === null ? "none" : `${placeLabel(model.shown.place)} — ${model.shown.label}`}</dd>
        <dt>Lag</dt>
        <dd>{model === null ? "—" : `${model.lagMs} ms`}</dd>
        <dt>Failures skipped</dt>
        <dd>{model === null ? "—" : String(model.failuresSkipped)}</dd>
        <dt>Phase</dt>
        <dd>{model?.phase ?? "—"}</dd>
        <dt>Activity</dt>
        <dd>{model?.activity ?? "—"}</dd>
        <dt>Poll</dt>
        <dd>{`${frame.pollIndex + 1} of ${frame.pollCount}`}</dd>
        <dt>Status fed</dt>
        <dd>{frame.status}</dd>
      </dl>
      <p className="hive-gallery__expect">{`Expect: ${galleryCase.expect}`}</p>
    </>
  );
}

interface CaseErrorBoundaryProps {
  title: string;
  children: ReactNode;
}

/** One case that fails to draw says so in its own section; the other cases keep rendering. */
class CaseErrorBoundary extends Component<CaseErrorBoundaryProps, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error): { error: Error } {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(`[hive-gallery] case "${this.props.title}" failed to draw`, error, info.componentStack);
  }

  render(): ReactNode {
    if (this.state.error) {
      return (
        <p className="hive-gallery__alert" role="alert">
          {`Case ${this.props.title} failed to draw: ${this.state.error.message}. The other cases are unaffected.`}
        </p>
      );
    }
    return this.props.children;
  }
}
