import { useState } from "react";

import type { AutopilotChange, AutopilotView } from "../../api/initiativeApi";
import { AUTOPILOT_PARALLEL_CHOICES } from "../../lib/scheduleFormat";
import { Button } from "../ui/Button";
import { Select } from "../ui/Select";
import { AutopilotTimingButton } from "./AutopilotTiming";

/**
 * The autopilot's switch: the parallel cap, Turn on, Turn off, and Timing.
 *
 * Off, a picked cap waits for "Turn on", which sends it with the switch;
 * running, a pick saves at once. The draft is keyed by `scopeId` so it never
 * follows the controls to another parent.
 */
export function AutopilotControls({
  scopeId,
  view,
  busy,
  unit,
  onTitle,
  className,
  selectClassName,
  onChange,
  onTiming,
}: {
  /** The parent whose autopilot this is; a draft cap belongs to it alone. */
  scopeId: string;
  view: AutopilotView;
  busy: boolean;
  /** What the autopilot runs, plural, for the cap's accessible name ("items", "tickets"). */
  unit: string;
  /** The Turn on button's title while it can be pressed. */
  onTitle: (parallel: number) => string;
  className?: string;
  selectClassName?: string;
  onChange: (change: AutopilotChange) => void;
  /** Saves the timer and schedule; rejects so the dialog can keep its fields and say why. */
  onTiming: (change: AutopilotChange) => Promise<unknown>;
}) {
  const [draft, setDraft] = useState<{ scopeId: string; parallel: number } | null>(null);
  const drafted = draft?.scopeId === scopeId ? draft.parallel : null;
  const parallel = view.enabled ? view.max_parallel : (drafted ?? view.max_parallel);
  const turnOnTitle = !view.available
    ? "The autopilot does not run on a sandbox server"
    : view.enabled
      ? "Already on"
      : onTitle(parallel);

  return (
    <div className={className}>
      <Select
        aria-label={`Most ${unit} the autopilot runs at once`}
        className={selectClassName}
        value={String(parallel)}
        disabled={busy}
        onChange={(e) => {
          const picked = Number(e.target.value);
          if (view.enabled) onChange({ max_parallel: picked });
          else setDraft({ scopeId, parallel: picked });
        }}
      >
        {AUTOPILOT_PARALLEL_CHOICES.map((n) => (
          <option key={n} value={n}>
            {n} at once
          </option>
        ))}
      </Select>
      <Button
        variant="primary"
        compact
        disabled={busy || !view.available || view.enabled}
        title={turnOnTitle}
        onClick={() => onChange({ enabled: true, max_parallel: parallel })}
      >
        Turn on
      </Button>
      <Button
        variant="secondary"
        compact
        disabled={busy || !view.enabled}
        title={
          view.enabled
            ? "Finish what is running, then stop: queued tickets that have not started wait until it is turned back on"
            : "Already off"
        }
        onClick={() => {
          setDraft(null);
          onChange({ enabled: false });
        }}
      >
        Turn off
      </Button>
      <AutopilotTimingButton view={view} busy={busy} onSave={onTiming} />
    </div>
  );
}
