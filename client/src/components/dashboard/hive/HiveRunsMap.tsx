// kept-for: lg-hive-office-2870 - contract stub for the pure view HiveAgentMap will render
import type { ReactElement } from "react";

import type { LogLine } from "../../../api/runLogTypes";
import type { ToolActsModel } from "../../../lib/hive/toolActs";

/** One run as the map reads it: the ledger's facts plus its log as last polled. */
export interface HiveRunInput {
  runId: string;
  runCode: string;
  agentId: string;
  stageKey: string;
  status: string;
  startedAt: string | null;
  finishedAt: string | null;
  adapter: string;
  callLinesExpected: boolean;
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

export function HiveRunsMap(_props: HiveRunsMapProps): ReactElement {
  throw new Error("HiveRunsMap is a contract stub; the implement stage of lg-hive-office-2870 builds it");
}
