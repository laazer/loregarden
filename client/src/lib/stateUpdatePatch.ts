/**
 * The PATCH an Update State modal save sends: only what the person changed.
 *
 * A move to parked carries what the ticket waits for. The server refuses to park
 * without a reason (lg-living-map-3460), so the modal collects one, and this is
 * where it joins the request.
 */

import type { StageStatus, TicketState } from "../api/client";

export interface StatePatchDraft {
  state: TicketState;
  stateLocked: boolean;
  workflowStageKey: string;
  workflowStageStatus: StageStatus;
  stageStatuses: Record<string, StageStatus>;
  /** What a ticket being parked waits for; read only on a move to parked. */
  waitReason: string;
  /** The day to look at it again, as yyyy-mm-dd, or "" for none. */
  wakeAt: string;
  /** The pull request whose merge ends the wait, or "" for none. */
  waitsForPr: string;
}

export interface StatePatch {
  state?: TicketState;
  auto_state?: boolean;
  wait_reason?: string;
  wake_at?: string;
  waits_for_pr?: string;
  workflow_stage_key?: string;
  workflow_stage_status?: StageStatus;
  stage_updates?: Record<string, StageStatus>;
}

/** True when the draft parks a ticket that is not parked yet: it then needs a reason. */
export function isParking(draft: StatePatchDraft, original: StatePatchDraft): boolean {
  return draft.state === "parked" && original.state !== "parked";
}

export function statePatch(draft: StatePatchDraft, original: StatePatchDraft): StatePatch {
  const patch: StatePatch = {};
  if (draft.state !== original.state) {
    patch.state = draft.state;
    patch.auto_state = false;
  } else if (draft.stateLocked !== original.stateLocked) {
    patch.auto_state = !draft.stateLocked;
  }
  if (isParking(draft, original)) {
    patch.wait_reason = draft.waitReason.trim();
    if (draft.wakeAt) patch.wake_at = draft.wakeAt;
    if (draft.waitsForPr.trim()) patch.waits_for_pr = draft.waitsForPr.trim();
  }
  if (draft.workflowStageKey !== original.workflowStageKey) {
    patch.workflow_stage_key = draft.workflowStageKey;
  }
  if (draft.workflowStageStatus !== original.workflowStageStatus) {
    patch.workflow_stage_status = draft.workflowStageStatus;
  }
  const stageUpdates: Record<string, StageStatus> = {};
  for (const [key, status] of Object.entries(draft.stageStatuses)) {
    if (original.stageStatuses[key] !== status) stageUpdates[key] = status;
  }
  if (Object.keys(stageUpdates).length > 0) patch.stage_updates = stageUpdates;
  return patch;
}
