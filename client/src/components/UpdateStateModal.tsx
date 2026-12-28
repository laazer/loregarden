import { useEffect, useMemo, useState } from "react";

import { IconCloseButton } from "./IconCloseButton";
import { Select } from "./ui/Select";
import { TICKET_STATE_COLORS, TICKET_STATE_LABELS } from "../lib/ticketStates";

import type { StageStatus, TicketDetail, TicketState } from "../api/client";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";
import { ModalShell } from "./ui/ModalShell";
import { stageStatusChoices } from "../lib/stageStatusChoices";
import { isParking, type StatePatchDraft } from "../lib/stateUpdatePatch";
import { PULL_REQUEST_PLACEHOLDER } from "../lib/waitEdits";
import { Textarea } from "./ui/Textarea";

export const TICKET_STATES: TicketState[] = [
  "backlog",
  "in_progress",
  "blocked",
  "parked",
  "done",
  "wont_do",
];

export const STATE_COLORS = TICKET_STATE_COLORS;

export const STATE_LABELS = TICKET_STATE_LABELS;

export type StateUpdateDraft = StatePatchDraft;

interface WorkflowStageOption {
  key: string;
  name: string;
}

interface UpdateStateModalProps {
  open: boolean;
  ticket: TicketDetail | null;
  workflowStages: WorkflowStageOption[];
  isSaving: boolean;
  onClose: () => void;
  onSave: (draft: StateUpdateDraft, original: StateUpdateDraft) => Promise<void>;
}

function draftFromTicket(ticket: TicketDetail): StateUpdateDraft {
  return {
    state: ticket.state,
    stateLocked: ticket.state_locked,
    workflowStageKey: ticket.workflow_stage_key,
    workflowStageStatus: ticket.workflow_stage_status,
    stageStatuses: Object.fromEntries(ticket.stages.map((s) => [s.key, s.status])),
    waitReason: "",
    wakeAt: "",
    waitsForPr: "",
  };
}

/** Tomorrow in the operator's zone, as yyyy-mm-dd: the earliest wake date the server takes. */
function tomorrow(): string {
  const day = new Date();
  day.setDate(day.getDate() + 1);
  const month = String(day.getMonth() + 1).padStart(2, "0");
  const date = String(day.getDate()).padStart(2, "0");
  return `${day.getFullYear()}-${month}-${date}`;
}

function draftsEqual(a: StateUpdateDraft, b: StateUpdateDraft): boolean {
  return (
    a.state === b.state &&
    a.stateLocked === b.stateLocked &&
    a.workflowStageKey === b.workflowStageKey &&
    a.workflowStageStatus === b.workflowStageStatus &&
    a.waitReason === b.waitReason &&
    a.wakeAt === b.wakeAt &&
    a.waitsForPr === b.waitsForPr &&
    JSON.stringify(a.stageStatuses) === JSON.stringify(b.stageStatuses)
  );
}

function setAllStageStatuses(
  stageKeys: string[],
  status: StageStatus,
  current: Record<string, StageStatus>,
): Record<string, StageStatus> {
  const next = { ...current };
  for (const key of stageKeys) next[key] = status;
  return next;
}

function markThroughStage(
  orderedKeys: string[],
  throughKey: string,
  doneStatus: StageStatus,
  pendingStatus: StageStatus,
  current: Record<string, StageStatus>,
): Record<string, StageStatus> {
  const next = { ...current };
  const throughIdx = orderedKeys.indexOf(throughKey);
  orderedKeys.forEach((key, i) => {
    next[key] = throughIdx >= 0 && i <= throughIdx ? doneStatus : pendingStatus;
  });
  return next;
}

function setSelectedStageStatuses(
  stageKeys: string[],
  status: StageStatus,
  current: Record<string, StageStatus>,
): Record<string, StageStatus> {
  return setAllStageStatuses(stageKeys, status, current);
}

export function UpdateStateModal({
  open,
  ticket,
  workflowStages,
  isSaving,
  onClose,
  onSave,
}: UpdateStateModalProps) {
  const original = useMemo(() => (ticket ? draftFromTicket(ticket) : null), [ticket]);
  const [draft, setDraft] = useState<StateUpdateDraft | null>(original);
  const [bulkStatus, setBulkStatus] = useState<StageStatus>("pending");
  const [selectedStageKeys, setSelectedStageKeys] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (open && ticket) {
      setDraft(draftFromTicket(ticket));
      setBulkStatus("pending");
      setSelectedStageKeys(new Set());
    }
  }, [open, ticket]);

  if (!open || !ticket || !draft || !original) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return <ModalShell open={false} onDismiss={undefined} labelledBy="update-state-title">{null}</ModalShell>;
  }

  const stageOptions = workflowStages.length
    ? workflowStages
    : ticket.stages.map((s) => ({ key: s.key, name: s.name }));

  const orderedStageKeys = ticket.stages.map((s) => s.key);
  const dirty = !draftsEqual(draft, original);
  const parking = isParking(draft, original);
  const missingReason = parking && !draft.waitReason.trim();

  const applyStageStatuses = (stageStatuses: Record<string, StageStatus>) => {
    setDraft((d) => d && { ...d, stageStatuses });
  };

  const toggleStageSelected = (key: string) => {
    setSelectedStageKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const selectAllStages = () => setSelectedStageKeys(new Set(orderedStageKeys));
  const clearStageSelection = () => setSelectedStageKeys(new Set());

  const applyToSelected = (status: StageStatus) => {
    if (selectedStageKeys.size === 0) return;
    applyStageStatuses(
      setSelectedStageStatuses([...selectedStageKeys], status, draft.stageStatuses),
    );
  };

  const selectedCount = selectedStageKeys.size;

  return (
    <ModalShell open onDismiss={onClose} labelledBy="update-state-title">
      <div className="modal-header">
        <div>
          <div className="state-label">Manual update</div>
          <h2 id="update-state-title" className="modal-title">
            Update state
          </h2>
          <p className="modal-subtitle">{ticket.title}</p>
        </div>
        <IconCloseButton onClick={onClose} />
      </div>

      <div className="modal-body">
        <section >
          <h3 className="modal-section-title">Ticket state · WHAT</h3>
          <span className="modal-field-label">Pick a status</span>
          <div className="modal-state-grid" role="radiogroup" aria-label="Ticket state">
            {TICKET_STATES.map((state) => {
              const active = draft.state === state;
              return (
                <label
                  key={state}
                  className={`modal-state-option${active ? " modal-state-option-active" : ""}${
                    state === "wont_do" ? " modal-state-option-wont-do" : ""
                  }`}
                >
                  <Input
                    type="radio"
                    name="ticket-state"
                    value={state}
                    checked={active}
                    disabled={isSaving}
                    onChange={() =>
                      setDraft((d) =>
                        d
                          ? {
                              ...d,
                              state,
                              stateLocked: state === "wont_do" ? true : d.stateLocked,
                            }
                          : d,
                      )
                    }
                  />
                  <span style={{ color: active ? STATE_COLORS[state] : undefined }}>
                    {STATE_LABELS[state]}
                  </span>
                </label>
              );
            })}
          </div>
          <label className="state-lock-toggle">
            <Input
              type="checkbox"
              checked={draft.stateLocked}
              disabled={isSaving || draft.state === "wont_do"}
              onChange={(e) =>
                setDraft((d) => d && { ...d, stateLocked: e.target.checked })
              }
            />
            Lock state (skip auto-sync from workflow)
            {draft.state === "wont_do" && (
              <span className="modal-hint"> — always locked for won't do</span>
            )}
          </label>
          {parking && (
            <div className="modal-wait-fields">
              <label className="modal-field">
                <span className="modal-field-label">What is it waiting for?</span>
                <Textarea
                  required
                  rows={2}
                  value={draft.waitReason}
                  disabled={isSaving}
                  aria-describedby="park-wait-hint"
                  onChange={(e) => setDraft((d) => d && { ...d, waitReason: e.target.value })}
                />
              </label>
              <label className="modal-field">
                <span className="modal-field-label">Until this pull request merges (optional)</span>
                <Input
                  value={draft.waitsForPr}
                  disabled={isSaving}
                  placeholder={PULL_REQUEST_PLACEHOLDER}
                  onChange={(e) => setDraft((d) => d && { ...d, waitsForPr: e.target.value })}
                />
              </label>
              <label className="modal-field">
                <span className="modal-field-label">Look again on (optional)</span>
                <Input
                  type="date"
                  min={tomorrow()}
                  value={draft.wakeAt}
                  disabled={isSaving}
                  onChange={(e) => setDraft((d) => d && { ...d, wakeAt: e.target.value })}
                />
              </label>
              <p id="park-wait-hint" className="modal-hint">
                Parking keeps the rest of the subtree moving. Say what this ticket waits for, so
                whoever looks next knows when it can move. Name a pull request in any repository and
                the ticket resumes by itself when it merges.
              </p>
            </div>
          )}
        </section>

        <section >
          <h3 className="modal-section-title">Workflow cursor · HOW</h3>
          <label className="modal-field">
            <span className="modal-field-label">Current stage</span>
            <Select
              className="filter-select"
              value={draft.workflowStageKey}
              disabled={isSaving || !stageOptions.length}
              onChange={(e) =>
                setDraft((d) => d && { ...d, workflowStageKey: e.target.value })
              }
            >
              {stageOptions.map((s) => (
                <option key={s.key} value={s.key}>
                  {s.name}
                </option>
              ))}
            </Select>
          </label>
          <label className="modal-field">
            <span className="modal-field-label">Stage status</span>
            <Select
              className="filter-select"
              value={draft.workflowStageStatus}
              disabled={isSaving}
              onChange={(e) =>
                setDraft(
                  (d) => d && { ...d, workflowStageStatus: e.target.value as StageStatus },
                )
              }
            >
              {stageStatusChoices(ticket.workflow_stage_status).map((s) => (
                <option key={s} value={s}>
                  {s.replace("_", " ")}
                </option>
              ))}
            </Select>
          </label>
        </section>

        <section >
          <div className="modal-section-header">
            <h3 className="modal-section-title">Lifecycle steps</h3>
          </div>
          <div className="modal-bulk-actions">
            <div className="modal-bulk-header">
              <span className="modal-field-label">Bulk update stages</span>
              <span className="modal-selection-count">
                {selectedCount > 0 ? `${selectedCount} selected` : "Check steps below"}
              </span>
            </div>
            <div className="modal-bulk-row">
              <Button
                variant="secondary" className="btn-compact"
                disabled={isSaving}
                onClick={selectAllStages}
              >
                Select all
              </Button>
              <Button
                variant="secondary" className="btn-compact"
                disabled={isSaving || selectedCount === 0}
                onClick={clearStageSelection}
              >
                Clear
              </Button>
            </div>
            <div className="modal-bulk-row">
              <Select
                aria-label="Status to apply to selected stages"
                className="filter-select"
                value={bulkStatus}
                disabled={isSaving}
                onChange={(e) => setBulkStatus(e.target.value as StageStatus)}
              >
                {stageStatusChoices(null).map((s) => (
                  <option key={s} value={s}>
                    {s.replace("_", " ")}
                  </option>
                ))}
              </Select>
              <Button
                variant="secondary" className="btn-compact"
                disabled={isSaving || selectedCount === 0}
                onClick={() => applyToSelected(bulkStatus)}
              >
                Apply to selected
              </Button>
            </div>
            <div className="modal-bulk-row modal-bulk-presets">
              <Button
                variant="secondary" className="btn-compact"
                disabled={isSaving}
                onClick={() =>
                  applyStageStatuses(
                    setAllStageStatuses(orderedStageKeys, "pending", draft.stageStatuses),
                  )
                }
              >
                All pending
              </Button>
              <Button
                variant="secondary" className="btn-compact"
                disabled={isSaving}
                onClick={() =>
                  applyStageStatuses(
                    setAllStageStatuses(orderedStageKeys, "done", draft.stageStatuses),
                  )
                }
              >
                All done
              </Button>
              <Button
                variant="secondary" className="btn-compact"
                disabled={isSaving || !draft.workflowStageKey}
                onClick={() =>
                  applyStageStatuses(
                    markThroughStage(
                      orderedStageKeys,
                      draft.workflowStageKey,
                      "done",
                      "pending",
                      draft.stageStatuses,
                    ),
                  )
                }
              >
                Done through cursor
              </Button>
            </div>
          </div>
          <div className="modal-stage-list">
            {ticket.stages.map((stage) => {
              const isSelected = selectedStageKeys.has(stage.key);
              return (
                <div
                  key={stage.key}
                  className={`modal-stage-row${isSelected ? " modal-stage-row-selected" : ""}`}
                >
                  <label className="modal-stage-check">
                    <Input
                      type="checkbox"
                      checked={isSelected}
                      disabled={isSaving}
                      onChange={() => toggleStageSelected(stage.key)}
                    />
                  </label>
                  <span className="modal-stage-name">
                    {stage.name}
                    {stage.optional && <span className="count-pill">optional</span>}
                  </span>
                  <Select
                    aria-label={`${stage.name} status`}
                    className="filter-select stage-status-select"
                    value={draft.stageStatuses[stage.key] ?? stage.status}
                    disabled={isSaving}
                    onChange={(e) =>
                      setDraft((d) =>
                        d
                          ? {
                              ...d,
                              stageStatuses: {
                                ...d.stageStatuses,
                                [stage.key]: e.target.value as StageStatus,
                              },
                            }
                          : d,
                      )
                    }
                  >
                    {stageStatusChoices(stage.status).map((st) => (
                      <option key={st} value={st}>
                        {st}
                      </option>
                    ))}
                  </Select>
                </div>
              );
            })}
          </div>
        </section>
      </div>

      <div className="modal-footer">
        <Button variant="secondary" disabled={isSaving} onClick={onClose}>
          Cancel
        </Button>
        <Button
          variant="primary"
          disabled={isSaving || !dirty || missingReason}
          title={missingReason ? "Say what it is waiting for to park it" : undefined}
          onClick={() => onSave(draft, original)}
        >
          {isSaving ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </ModalShell>
  );
}
