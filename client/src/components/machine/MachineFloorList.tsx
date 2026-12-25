/**
 * The DOM list twin: one linked row per live run, keyboard-operable.
 *
 * `lg-hive-workplace-900`, R12. The floor answers "who is working right now?"
 * and this answers "which one do I open?", so it is a list rather than a table
 * (CLAUDE.md's layout table): a name plus three short tags, the whole row a
 * single control, in the feed's order with no grouping and no filter — 12 rows
 * is well under `findUsabilityProblems`' 50-row filter threshold.
 *
 * A row carries exactly **four** visible text fields: its label, its agent, its
 * stage, and its activity. The elapsed time and the staleness are in the
 * `aria-label` only. A fifth field would make `findUsabilityProblems` call the
 * list a table at this volume, and it would be right.
 */

import { floorActivity, floorField, floorRowLabel, floorRunAriaLabel } from "../../lib/hive/floorText";
import type { HiveRunBody } from "../../lib/hive/runBodies";
import { Button } from "../ui/Button";

export interface MachineFloorListProps {
  bodies: readonly HiveRunBody[];
  /** Opens the run's ticket, or the approval inbox scoped to it. */
  onActivate: (body: HiveRunBody) => void;
  /** The run whose scoped inbox is open, so its row can say so and rest. */
  openRunId: string | null;
  registerRow: (id: string, element: HTMLElement | null) => void;
}

/** Whether activating this run opens the drawer rather than navigating. */
export function opensInbox(body: HiveRunBody): boolean {
  return body.status === "awaiting" || body.status === "blocked";
}

export function MachineFloorList({
  bodies,
  onActivate,
  openRunId,
  registerRow,
}: MachineFloorListProps) {
  return (
    <ul className="floor-list" data-testid="floor-list">
      {bodies.map((body) => {
        const activity = floorActivity(body.status, body.liveness);
        const opener = opensInbox(body);
        const open = opener && openRunId === body.id;
        return (
          <li key={body.id} className="floor-list__item">
            <Button
              variant="plain"
              className="floor-row"
              data-testid="floor-row"
              data-run-id={body.id}
              ref={(element: HTMLButtonElement | null) => registerRow(body.id, element)}
              aria-label={floorRunAriaLabel(body, activity)}
              aria-expanded={opener ? open : undefined}
              disabled={open}
              onClick={() => onActivate(body)}
              // Enter and Space are handled here and the default is prevented,
              // rather than left to the button's own activation: jsdom does not
              // synthesize the click a browser would, so without this the
              // keyboard path is untested, and without the `preventDefault`
              // a browser would activate twice — two history entries for one
              // Enter.
              onKeyDown={(event) => {
                if (event.key !== "Enter" && event.key !== " ") return;
                event.preventDefault();
                onActivate(body);
              }}
            >
              <span className="floor-row__label">{floorRowLabel(body)}</span>
              <span className="floor-row__tag" title={floorField(body.agentId)}>{floorField(body.agentId)}</span>
              <span className="floor-row__tag" title={floorField(body.stageKey)}>{floorField(body.stageKey)}</span>
              <span className={activity.className} data-testid="floor-row-activity">
                {activity.text}
              </span>
            </Button>
          </li>
        );
      })}
    </ul>
  );
}
