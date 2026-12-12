import type { ReactNode } from "react";

import type { WorkflowStageView } from "../../api/types";
import { stageAgentMeta, stageKindLabel, stageStatusMeta, willRerunStageKeys } from "../../lib/stageDisplay";
import { stageRowMeta, type StageRunSummary } from "../../lib/stageSummary";
import { vineMark } from "../../lib/vine";
import { VineNode } from "../vine/VineNode";

import "./StageVineList.css";

/**
 * How much each row says. A panel row is one line, because the ticket page
 * shows the current stage's agent and note beside the list. A card row stands
 * alone in a chat thread, so it also says its status in words, and its agent
 * and note on a second line.
 */
export type StageVineDensity = "panel" | "card";

interface StageVineListProps {
  stages: WorkflowStageView[];
  currentStageKey: string;
  density?: StageVineDensity;
  /** Done stages the run will visit again; pass it when `stages` is a window of the full list. */
  rerunKeys?: ReadonlySet<string>;
  /** The vine index of `stages[0]`, so a window keeps each node's shape from the full list. */
  startIndex?: number;
  /** How long each stage took and whether it is failing, from the ticket's ledger. */
  summaries?: ReadonlyMap<string, StageRunSummary>;
  /** A stage's own controls, at the end of its row. */
  renderActions?: (stage: WorkflowStageView) => ReactNode;
  id?: string;
}

/** The ticket's stages on the vine: one renderer for every frame that lists them. */
export function StageVineList({
  stages,
  currentStageKey,
  density = "panel",
  rerunKeys,
  startIndex = 0,
  summaries,
  renderActions,
  id,
}: StageVineListProps) {
  const rerun = rerunKeys ?? willRerunStageKeys(stages);
  return (
    <ol className="twf-stages" aria-label="Stages" id={id}>
      {stages.map((stage, index) => (
        <StageVineRow
          key={stage.key}
          stage={stage}
          index={startIndex + index}
          last={index === stages.length - 1}
          current={stage.key === currentStageKey}
          density={density}
          rerun={rerun.has(stage.key)}
          summary={summaries?.get(stage.key)}
          actions={renderActions?.(stage)}
        />
      ))}
    </ol>
  );
}

function StageVineRow({
  stage,
  index,
  last,
  current,
  density,
  rerun,
  summary,
  actions,
}: {
  stage: WorkflowStageView;
  index: number;
  last: boolean;
  current: boolean;
  density: StageVineDensity;
  /** Done on an earlier pass; the run will visit it again. */
  rerun: boolean;
  summary: StageRunSummary | undefined;
  actions: ReactNode;
}) {
  const failing = summary?.failing ?? false;
  const statusLabel = failing ? "Failing" : stageStatusMeta(stage.status).label;
  const card = density === "card";
  // A card has no other place that says the status, so it says it here.
  const base = stageRowMeta(stage, summary) || (card ? statusLabel : "");
  const meta = rerun ? (base ? `${base} · runs again` : "runs again") : base;
  const { agent, skill } = stageAgentMeta(stage);
  const detail = card && (agent || stage.note);
  const className = [
    "twf-stage",
    `twf-stage--${stage.status}`,
    card ? "twf-stage--card" : "",
    current ? "is-current" : "",
    failing ? "is-failing" : "",
    rerun ? "is-rerun" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <li className={className} aria-current={current ? "step" : undefined}>
      <VineNode index={index} mark={vineMark(stage.status, current)} last={last} rerun={rerun} />
      <span className="twf-name" title={stageKindLabel(stage) ?? undefined}>
        {stage.name}
      </span>
      {/* The vine mark is decoration; this is what it says. */}
      <span className="twf-sr">
        {statusLabel}
        {current ? ", current stage" : ""}
      </span>
      {meta ? (
        <span className="twf-meta" aria-hidden={card && !rerun && base === statusLabel ? true : undefined}>
          {meta}
        </span>
      ) : null}
      {actions}
      {detail ? (
        <span className="twf-detail">
          {agent ? <span className="twf-detail-agent">{skill ? `${agent} · ${skill}` : agent}</span> : null}
          {stage.note ? (
            <span className="twf-detail-note" data-status={stage.status}>
              {stage.note}
            </span>
          ) : null}
        </span>
      ) : null}
    </li>
  );
}
