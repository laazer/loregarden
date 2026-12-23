import { useId, type ReactNode } from "react";

import { DRIVE_OUTCOME_LABEL, DRIVE_TRIGGER_LABEL, type DriveView } from "../../../api/driveTypes";
import type { AutopilotView, InitiativePlan } from "../../../api/initiativeApi";
import { keepGoingSummary } from "../../../lib/keepGoing";
import { AUTOPILOT_PARALLEL_CHOICES } from "../../../lib/scheduleFormat";
import { AutopilotTimingButton, AutopilotTimingSummary } from "../../autopilot/AutopilotTiming";
import { relativeTime } from "../../chat/relativeTime";
import { Button } from "../../ui/Button";
import { Select } from "../../ui/Select";
import { useKeepGoing } from "./useKeepGoing";
import "./KeepGoing.css";

/** `card`: a full-width section. `strip`: two lines above a thread. `stack`: a narrow side column. */
export type KeepGoingLayout = "card" | "strip" | "stack";

function SwitchRow({
  label,
  hint,
  title,
  checked,
  disabled,
  reason = false,
  saving,
  onToggle,
  children,
}: {
  label: string;
  hint: string;
  title?: string;
  checked: boolean;
  disabled: boolean;
  /** The hint says why the switch cannot be used, so it shows in every layout. */
  reason?: boolean;
  saving: boolean;
  onToggle: (next: boolean) => void;
  children?: ReactNode;
}) {
  const id = useId();
  const shown = saving || reason ? " keep-going-hint--shown" : "";
  return (
    <div className="keep-going-row">
      <Button
        variant="plain"
        className="keep-going-switch"
        role="switch"
        aria-checked={checked}
        aria-labelledby={`${id}-label`}
        aria-describedby={`${id}-hint`}
        aria-busy={saving}
        disabled={disabled || saving}
        title={title ?? hint}
        onClick={() => onToggle(!checked)}
      >
        <span className="keep-going-knob" aria-hidden />
      </Button>
      <div className="keep-going-text">
        <span id={`${id}-label`} className="keep-going-label">
          {label}
        </span>
        <span id={`${id}-hint`} className={`keep-going-hint${shown}`}>
          {saving ? "Saving…" : hint}
        </span>
      </div>
      {children ? <div className="keep-going-controls">{children}</div> : null}
    </div>
  );
}

function parallelChoices(current: number): number[] {
  return [...new Set([...AUTOPILOT_PARALLEL_CHOICES, current])].sort((a, b) => a - b);
}

function StartRow({
  autopilot,
  change,
}: {
  autopilot: AutopilotView;
  change: ReturnType<typeof useKeepGoing>["autopilot"];
}) {
  const toggling = change.isPending && change.variables?.enabled !== undefined;
  return (
    <SwitchRow
      label="Start ready tickets"
      hint="Autopilot. Starts the next ticket when there's room, critical path first. Never starts work marked for a person."
      title={
        autopilot.enabled
          ? "Turning it off lets what is running finish; queued tickets that have not started wait"
          : undefined
      }
      checked={autopilot.enabled}
      disabled={change.isPending || (!autopilot.available && !autopilot.enabled)}
      saving={toggling}
      onToggle={(enabled) => change.mutate({ enabled })}
    >
      <Select
        aria-label="Most tickets that run at once"
        title="Also caps the tickets Baxter starts from this initiative's chat"
        value={String(autopilot.max_parallel)}
        disabled={change.isPending}
        onChange={(e) => change.mutate({ max_parallel: Number(e.target.value) })}
      >
        {parallelChoices(autopilot.max_parallel).map((n) => (
          <option key={n} value={n}>
            {n} at once
          </option>
        ))}
      </Select>
      <AutopilotTimingButton
        view={autopilot}
        busy={change.isPending}
        onSave={(timing) => change.mutateAsync(timing)}
      />
    </SwitchRow>
  );
}

function wakeHint(drive: DriveView): string {
  if (!drive.enabled && !drive.has_thread) {
    return "Send Baxter a message on this initiative first: that chat is the one it wakes.";
  }
  return "Baxter takes a turn in this initiative's chat when a ticket blocks, finished work doesn't land, or a turn fails. Each wake uses a model turn.";
}

function lastWakeLine(drive: DriveView): string {
  const wake = drive.last_wake;
  if (!wake) return drive.enabled ? "Baxter has not needed to wake yet." : "";
  const what = wake.trigger ? `${DRIVE_TRIGGER_LABEL[wake.trigger]} · ` : "";
  return `Last wake ${relativeTime(wake.created_at)}: ${what}${DRIVE_OUTCOME_LABEL[wake.outcome]}`;
}

function Notices({ autopilot, drive }: { autopilot: AutopilotView; drive: DriveView }) {
  const lastWake = lastWakeLine(drive);
  return (
    <>
      <div className="keep-going-notes">
        <AutopilotTimingSummary view={autopilot} className="keep-going-note" />
        {lastWake ? <p className="keep-going-note">{lastWake}</p> : null}
      </div>
      {autopilot.paused_reason ? (
        <p className="keep-going-alert" role="alert">
          Autopilot stopped itself: {autopilot.paused_reason}
        </p>
      ) : null}
      {drive.stopped_reason && !drive.enabled ? (
        <p className="keep-going-alert" role="alert">
          Baxter stopped waking itself: {drive.stopped_reason}. The chat says what it needs.
        </p>
      ) : null}
    </>
  );
}

/**
 * "Does this initiative keep moving when I am not here?"
 *
 * The two switches that decide it, together: the autopilot starts ready
 * tickets, and the wake switch (Drive, on the server) has Baxter take a turn
 * when work stalls. They were on separate tabs, and nothing said what the pair
 * added up to, so an initiative with both off just went quiet.
 *
 * The parallel cap saves at once whichever way the switch is, because it also
 * caps what the chat starts by name. A switch in flight is disabled and says
 * "Saving…"; a failure toasts and leaves it as the server has it.
 */
export function KeepGoing({
  initiativeId,
  plan,
  layout,
  action,
}: {
  initiativeId: string;
  plan: Pick<InitiativePlan, "autopilot" | "drive">;
  layout: KeepGoingLayout;
  /** The one-off alternative to the switches: "Ask Baxter to finish this". */
  action?: ReactNode;
}) {
  const { autopilot, drive } = plan;
  const change = useKeepGoing(initiativeId);
  const noThread = !drive.enabled && !drive.has_thread;
  const titleId = useId();
  return (
    <section className={`keep-going keep-going--${layout}`} aria-labelledby={titleId}>
      <header className="keep-going-head">
        <div className="keep-going-heading">
          <h2 id={titleId} className="keep-going-title">
            Keep going without me
          </h2>
          <p className="keep-going-summary" aria-live="polite">
            {keepGoingSummary(autopilot, drive.enabled)}
          </p>
        </div>
        {action}
      </header>
      <div className="keep-going-rows">
        <StartRow autopilot={autopilot} change={change.autopilot} />
        <SwitchRow
          label="Wake Baxter when work stalls"
          hint={wakeHint(drive)}
          checked={drive.enabled}
          disabled={noThread}
          reason={noThread}
          saving={change.drive.isPending}
          onToggle={(enabled) => change.drive.mutate(enabled)}
        />
      </div>
      <Notices autopilot={autopilot} drive={drive} />
    </section>
  );
}
