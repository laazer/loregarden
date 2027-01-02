/**
 * The queue, as lanes.
 *
 * Each slot is a serial pipeline: what is running in it, and the tickets queued
 * behind it. Adding a ticket to an idle lane starts it; adding to a busy one
 * puts it in line, and it starts on its own when the lane frees. There is no
 * Start button and nothing staged in the browser — adding is committing, which
 * is the only way a queued entry can start itself later.
 *
 * Two things here used to be invented. Every progress bar measured against a
 * hardcoded 300-second run, and "estimated clear" was 300 plus 300 per queued
 * run — so a two-second run and a twenty-minute run drew identical bars, and a
 * queue of three across three slots read as three times the wait it was. Both
 * now come from the server's median of what that agent has actually taken, and
 * when there is no history to draw on the UI says so rather than guessing.
 *
 * What they were replaced *with* was still not the truth. A lane runs a whole
 * ticket and everything under it, so a card priced at one agent's median said
 * four minutes for a feature with nine child tasks behind it, and every lane
 * drew the indeterminate bar because no single median could describe it. The
 * server now sends the remaining pipeline of the whole subtree, and a wait is
 * measured down the entry's own lane rather than across the pool — a lane is
 * serial, so position 3 does not start when some other lane drains.
 */

import { useMemo, useRef, useState, type ReactNode } from 'react';
import { IconCloseButton } from './IconCloseButton';
import { Button } from './ui/Button';
import { StatusChip } from './ui/StatusChip';
import { WhyDialog } from './ui/WhyDialog';
import { AddToTabItems } from './AddToTabMenu';
import { OverflowMenu, OverflowMenuItem } from './OverflowMenu';
import { QueueSlotTicketPicker } from './QueueSlotTicketPicker';
import { QueueAddToLaneModal, type QueueAddRequest } from './QueueAddToLaneModal';
import { QueueCapacityWaitBand } from './QueueCapacityWaitBand';
import {
  useRunningChildTickets,
  type RunningChildTicket,
} from '../hooks/useRunningChildTickets';
import { useQueueStatus } from '../state/QueueStatusContext';
import { queueLanesApi } from '../lib/queueLanesApi';
import type {
  LaneAttentionEntry,
  LaneEntry,
} from '../lib/queueSocket';
import { describeError } from '../state/toastStore';
import { navigateToTicket } from '../lib/useAppNavigation';
import { runStatusChip } from '../lib/ticketStates';
import type { ChipStatus } from '../lib/statusTone';
import {
  LaneTicketMenu,
  RunningSlotBody,
  TicketHierarchy,
  TicketMenuItems,
  TicketStateChips,
} from './QueueRunningSlot';
import {
  formatDuration,
  formatEstimate,
  runningChildFromLabels,
  treeSummary,
} from '../lib/queueRunFormat';

// A slot with no run in it: nothing is wrong, and nothing is happening. The
// lane's title already says "Available"; the chip gives its state, not a repeat.
const FREE_SLOT: ChipStatus = { tone: 'idle', label: 'Idle' };
import './ParallelQueueVisualization.css';
import { progressFillStyle } from '../lib/progressFill';

/**
 * The one menu a lane header carries.
 *
 * One `⋯` per thing. This used to be the running ticket's actions only, and
 * "add this lane to a tab" arrived as a second trigger beside it — two menus on
 * one header, with no way to tell which held what. The lane is the thing the
 * header is about, so the lane's menu is where both live, and it is rendered
 * whether or not anything is running: an idle lane is still a lane you may want
 * to watch in a tab.
 */
function LaneMenu({
  slotNumber,
  running,
  onAddTicket,
}: {
  slotNumber: number;
  /** The ticket holding the slot, when one does. */
  running?: { label: string; ticketId: string; runningChild?: RunningChildTicket };
  onAddTicket: () => void;
}) {
  return (
    // Named for both. "Lane 1 actions" alone lost which ticket the go-to items
    // act on, and left `running.label` passed and unread — the tell that it had
    // been dropped rather than decided against.
    <OverflowMenu
      label={running ? `Lane ${slotNumber} · ${running.label} actions` : `Lane ${slotNumber} actions`}
    >
      {running ? (
        <TicketMenuItems ticketId={running.ticketId} runningChild={running.runningChild} />
      ) : null}
      <OverflowMenuItem onSelect={onAddTicket}>Add ticket</OverflowMenuItem>
      <AddToTabItems
        primitiveId="queue_lane"
        values={new Map([['slot', String(slotNumber)]])}
        title={`Lane ${slotNumber}`}
      />
    </OverflowMenu>
  );
}

/**
 * When a queued ticket starts, and how much work it is.
 *
 * Both halves used to be missing, and the second is why the first was wrong:
 * an entry's wait is everything ahead of it in *its own lane*, and each of
 * those is a whole ticket tree rather than a single agent run.
 */
function LaneEntryTiming({ entry }: { entry: LaneEntry }) {
  const wait = formatEstimate(entry.estimated_wait_seconds);
  const duration = formatEstimate(entry.estimated_remaining_seconds);
  const tree = treeSummary(entry.ticket_tree_estimate);

  if (!wait && !duration) return null;

  return (
    <div className="queue-lane-item-timing" data-testid={`lane-entry-${entry.entry_id}-timing`}>
      {wait ? <span>{wait === 'now' ? 'starts next' : `starts in ${wait}`}</span> : null}
      {duration ? <span>{duration} of work</span> : null}
      {tree ? <span>{tree}</span> : null}
    </div>
  );
}

const ATTENTION_LABEL: Record<LaneAttentionEntry['outcome'], string> = {
  blocked: 'Blocked',
  failed: 'Failed',
};

/** "Aug 9, 14:32", or nothing when the entry never recorded an end. */
function formatWhen(entry: LaneAttentionEntry): string {
  const stamp = entry.finished_at ?? entry.started_at;
  if (!stamp) return '';
  const parsed = new Date(stamp);
  if (Number.isNaN(parsed.getTime())) return '';
  return parsed.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/**
 * `headerSlot` carries the link to Machine capacity. Passed in rather than imported so
 * this component keeps knowing nothing about the docker pool — it draws lanes,
 * and which board is on screen is the dashboard's decision.
 */
export function ParallelQueueVisualization({ headerSlot }: { headerSlot?: ReactNode } = {}) {
  const {
    lanes,
    stats,
    estimatedClearSeconds,
    estimatedWaitSeconds,
    isWebSocket,
    waitingForCapacity,
  } = useQueueStatus();
  // Seconds, not the rounded minutes the server used to send: an entry that has
  // waited 40 seconds is not "0m", and that was the only figure proving the
  // queue was moving at all.
  const longestWait = stats?.longest_wait_seconds ?? 0;

  const [pendingAdd, setPendingAdd] = useState<QueueAddRequest | null>(null);
  const [laneError, setLaneError] = useState<string | null>(null);
  const [busyEntryId, setBusyEntryId] = useState<string | null>(null);
  // What the last accepted lane move did, for the operator who cannot see the
  // row jump: the socket re-render is the state change, and this is what says
  // it landed. A sibling of `queue-inline-error`, never the same node.
  const [laneMoveNotice, setLaneMoveNotice] = useState<string | null>(null);
  const [draggedEntry, setDraggedEntry] = useState<LaneEntry | null>(null);
  // Scopes the post-move focus lookup to this board, so a second queue surface
  // on the same page (the `queue_lane` primitive) cannot be focused instead.
  const panelRef = useRef<HTMLDivElement>(null);
  // Which lane's ticket picker is open, when one is. Lifted because the lane's
  // menu offers "Add ticket" and the picker itself sits further down the card.
  const [pickerOpenSlot, setPickerOpenSlot] = useState<number | null>(null);

  const slotUsagePercent = stats?.max_concurrent
    ? ((stats.active_count || 0) / stats.max_concurrent) * 100
    : 0;

  const totalWaiting = useMemo(
    () => (lanes ?? []).reduce((sum, lane) => sum + lane.waiting.length, 0),
    [lanes]
  );

  const runningTicketIds = useMemo(
    () => (lanes ?? []).flatMap((lane) => (lane.running ? [lane.running.ticket_id] : [])),
    [lanes]
  );

  const waitingTicketIds = useMemo(
    () => (lanes ?? []).flatMap((lane) => lane.waiting.map((entry) => entry.ticket_id)),
    [lanes]
  );

  // Every ticket the board already knows about, so the picker cannot offer one
  // that is running or queued somewhere else.
  const claimedTicketIds = useMemo(
    () => [...runningTicketIds, ...waitingTicketIds],
    [runningTicketIds, waitingTicketIds]
  );

  // A running parent can be waiting on a child too, so both halves of a lane
  // ask the same question.
  const runningChildByParent = useRunningChildTickets(claimedTicketIds, runningTicketIds);

  // `idle` used to be computed from lanes alone, which became FALSE the moment
  // a run could give its lane back: seven runs parked in the capacity line with
  // six empty lanes would have printed "add a ticket to one to get started",
  // which is the same "the board cannot tell" cost in a new place (D9).
  const idle = !(lanes ?? []).some((lane) => lane.running || lane.waiting.length);
  const waitingCount = waitingForCapacity?.length ?? 0;

  /**
   * Nothing optimistic: the socket reports what the server did, and a lane the
   * server declined to change would be a lie the board could not take back.
   */
  const runLaneAction = async (
    action: () => Promise<unknown>,
    entryId: string,
    /** Runs only once the server accepted — focus and the notice, for a move. */
    onAccepted?: () => void
  ) => {
    setLaneError(null);
    setLaneMoveNotice(null);
    setBusyEntryId(entryId);
    try {
      await action();
      onAccepted?.();
    } catch (error) {
      setLaneError(describeError(error, 'Lane update failed'));
    } finally {
      setBusyEntryId(null);
    }
  };

  /**
   * Move a queued entry to the back of `slotNumber`'s queue — exactly what
   * dropping the row on that lane card does.
   *
   * Focus is moved deliberately: the row unmounts from the source lane under
   * the socket re-render, and `OverflowMenu`'s own focus return would then
   * leave a keyboard operator on `<body>`. The destination's trigger is found
   * by its label prefix rather than the whole string, because a lane holding a
   * running ticket is labelled `Lane {N} · {ticket} actions` (LaneMenu above)
   * and only an idle one is the bare `Lane {N} actions`.
   */
  const moveEntryToLane = (entry: LaneEntry, slotNumber: number, label: string) => {
    const destination = (lanes ?? []).find((lane) => lane.slot_number === slotNumber);
    const position = (destination?.waiting.length ?? 0) + 1;
    void runLaneAction(
      () => queueLanesApi.move(entry.entry_id, slotNumber, position),
      entry.entry_id,
      () => {
        setLaneMoveNotice(`Moved ${label} to slot ${slotNumber}.`);
        panelRef.current
          ?.querySelector<HTMLButtonElement>(`button[aria-label^="Lane ${slotNumber} "]`)
          ?.focus();
      }
    );
  };

  return (
    <div className="queue-panel" ref={panelRef}>
      <div className="queue-panel-head">
        <h2 className="queue-panel-title">Parallel Execution Queue</h2>
        {headerSlot}
        <div className={`queue-conn${isWebSocket ? ' queue-conn--live' : ''}`}>
          <span className="queue-conn-dot" aria-hidden />
          {isWebSocket ? 'Connected' : 'Polling'}
        </div>
      </div>

      <div className="queue-stat-grid">
        <div className="queue-stat">
          <div className="queue-stat-label">Slot usage</div>
          <div className="queue-stat-value">
            {stats?.active_count || 0}/{stats?.max_concurrent || 3}
          </div>
          <div className="queue-stat-bar">
            <div className="queue-stat-bar-fill" style={progressFillStyle(slotUsagePercent)} />
          </div>
        </div>

        <div className="queue-stat">
          <div className="queue-stat-label">Queued</div>
          <div className="queue-stat-value">{totalWaiting}</div>
          <div className="queue-stat-sub">
            {totalWaiting ? 'tickets waiting in lanes' : 'no queue'}
          </div>
        </div>

        <div className="queue-stat">
          <div className="queue-stat-label">Est. clear</div>
          <div className="queue-stat-value" data-testid="queue-est-clear">
            {estimatedClearSeconds === null ? '—' : formatDuration(estimatedClearSeconds)}
          </div>
          <div className="queue-stat-sub">
            {estimatedClearSeconds === null
              ? 'no run history yet'
              : // Not "all runs": a lane runs a ticket and its children, and
                // this figure is the whole of that work.
                'every queued ticket done in'}
          </div>
        </div>

        <div className="queue-stat">
          <div className="queue-stat-label">Wait time</div>
          {/* Projected, not elapsed. The old figure was how long the oldest
              entry had already sat there, which answered a question nobody
              asked of a queue: what they want is when their ticket starts. */}
          <div className="queue-stat-value" data-testid="queue-wait-time">
            {!totalWaiting
              ? '—'
              : estimatedWaitSeconds === null
                ? '—'
                : formatEstimate(estimatedWaitSeconds)}
          </div>
          <div className="queue-stat-sub">
            {!totalWaiting
              ? 'no queue'
              : estimatedWaitSeconds === null
                ? 'no run history yet'
                : `until the last one starts${
                    longestWait ? ` · waiting ${formatDuration(longestWait)}` : ''
                  }`}
          </div>
        </div>
      </div>

      <div className="queue-section-head">
        <span className="queue-section-title">Execution lanes</span>
        <span className="queue-section-hint">
          Adding runs it, or queues it behind what is already there
        </span>
      </div>

      {laneMoveNotice ? (
        <div className="queue-inline-status" role="status">
          {laneMoveNotice}
        </div>
      ) : null}

      {laneError ? (
        <div className="queue-inline-error" role="alert">
          <span className="queue-inline-error-dot" aria-hidden />
          <span className="queue-inline-error-message">{laneError}</span>
          <IconCloseButton onClick={() => setLaneError(null)} aria-label="Dismiss error" />
        </div>
      ) : null}

      <div className="queue-slot-grid">
        {(lanes ?? []).map((lane) => (
          <div
            key={`slot-${lane.slot_number}`}
            className={`queue-slot${lane.running ? ' queue-slot--busy' : ''}`}
            data-testid={`slot-${lane.slot_number}`}
            onDragOver={(event) => {
              if (draggedEntry) event.preventDefault();
            }}
            onDrop={() => {
              if (!draggedEntry) return;
              // Dropped on the lane itself: join the back of that lane's queue.
              void runLaneAction(
                () =>
                  queueLanesApi.move(
                    draggedEntry.entry_id,
                    lane.slot_number,
                    lane.waiting.length + 1
                  ),
                draggedEntry.entry_id
              );
              setDraggedEntry(null);
            }}
          >
            <div className="queue-slot-head">
              <span className="queue-slot-dot" aria-hidden />
              <span className="queue-slot-name">Slot {lane.slot_number}</span>
              <StatusChip
                {...(lane.running ? runStatusChip(lane.running.status) : FREE_SLOT)}
                className="queue-slot-status"
              />
              <LaneMenu
                slotNumber={lane.slot_number}
                onAddTicket={() => setPickerOpenSlot(lane.slot_number)}
                running={
                  lane.running
                    ? {
                        label:
                          lane.running.running_descendant?.code ||
                          lane.running.ticket_code ||
                          lane.running.ticket_title ||
                          lane.running.ticket_id,
                        ticketId: lane.running.ticket_id,
                        runningChild: runningChildFromLabels(
                          lane.running.running_descendant,
                          runningChildByParent.get(lane.running.ticket_id),
                        ),
                      }
                    : undefined
                }
              />
            </div>

            <div className="queue-slot-body">
              {lane.running ? (
                <RunningSlotBody run={lane.running} slotNumber={lane.slot_number} />
              ) : (
                <>
                  <div className="queue-slot-title">Available</div>
                  <div className="queue-slot-sub">Idle · add a ticket to start one</div>
                </>
              )}

              {lane.attention?.length ? (
                <div
                  className="queue-lane-attention"
                  data-testid={`slot-${lane.slot_number}-attention`}
                >
                  <div className="queue-lane-attention-header">
                    <div className="queue-lane-attention-label">
                      Stopped in this lane ({lane.attention_total ?? lane.attention.length})
                    </div>
                    <Button
                      variant="plain"
                      compact
                      disabled={busyEntryId === `lane:${lane.slot_number}`}
                      aria-label={`Clear all stopped tickets from slot ${lane.slot_number}`}
                      onClick={() =>
                        void runLaneAction(
                          () => queueLanesApi.dismissLane(lane.slot_number),
                          `lane:${lane.slot_number}`
                        )
                      }
                    >
                      {busyEntryId === `lane:${lane.slot_number}` ? 'Clearing…' : 'Clear all'}
                    </Button>
                  </div>
                  {/* The rows scroll; the count above them does not, so a lane
                      you have scrolled into still says what you are reading. */}
                  <div className="queue-lane-scroller">
                  {lane.attention.map((entry) => (
                    <div
                      key={entry.entry_id}
                      className={`queue-lane-attention-item${
                        busyEntryId === entry.entry_id ? ' is-busy' : ''
                      }`}
                      data-testid={`lane-attention-${entry.entry_id}`}
                    >
                      <span
                        className="queue-lane-attention-badge"
                        data-outcome={entry.outcome}
                      >
                        {ATTENTION_LABEL[entry.outcome] ?? entry.outcome}
                      </span>
                      <div className="queue-lane-attention-copy">
                        <div className="queue-lane-attention-title">
                          {entry.ticket_title || entry.ticket_id}
                        </div>
                        <div className="queue-lane-attention-sub">
                          {[
                            entry.ticket_external_id,
                            entry.workspace_slug || entry.workspace_name,
                            entry.last_stage_key,
                            formatWhen(entry),
                            // Repeat attempts collapse onto the newest card, so
                            // say how many stopped rather than dropping them.
                            entry.stopped_count > 1 ? `${entry.stopped_count} stops` : '',
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </div>
                      </div>
                      {entry.failure_reason ? (
                        <WhyDialog
                          label={`Why ${entry.ticket_external_id || entry.ticket_title} stopped`}
                          title={ATTENTION_LABEL[entry.outcome] ?? entry.outcome}
                          subtitle={entry.ticket_title || entry.ticket_id}
                        >
                          <p className="why-recorded">{entry.failure_reason}</p>
                        </WhyDialog>
                      ) : null}
                      <OverflowMenu label={`${entry.ticket_external_id || entry.ticket_title} actions`}>
                        <OverflowMenuItem onSelect={() => navigateToTicket(entry.ticket_id)}>
                          Go to ticket
                        </OverflowMenuItem>
                        <OverflowMenuItem
                          onSelect={() =>
                            setPendingAdd({
                              ticketId: entry.ticket_id,
                              slotNumber: lane.slot_number,
                              workspaceSlug: entry.workspace_slug,
                              laneIsIdle: !lane.running,
                            })
                          }
                        >
                          Re-queue in this lane
                        </OverflowMenuItem>
                      </OverflowMenu>
                      <IconCloseButton
                        disabled={busyEntryId === entry.entry_id}
                        aria-label={`Dismiss ${entry.ticket_external_id || entry.ticket_title} from slot ${lane.slot_number}`}
                        onClick={() =>
                          void runLaneAction(
                            () => queueLanesApi.dismiss(entry.entry_id),
                            entry.entry_id
                          )
                        }
                      />
                    </div>
                  ))}
                  {(lane.attention_total ?? 0) > lane.attention.length ? (
                    <div className="queue-lane-attention-more">
                      {(lane.attention_total ?? 0) - lane.attention.length} older not shown
                    </div>
                  ) : null}
                  </div>
                </div>
              ) : null}

              {lane.waiting.length ? (
                <div className="queue-lane-queue" data-testid={`slot-${lane.slot_number}-queue`}>
                  <div className="queue-lane-queue-label">
                    Next in this lane ({lane.waiting.length})
                  </div>
                  <div className="queue-lane-scroller">
                  {lane.waiting.map((entry) => {
                    const runningChild = runningChildFromLabels(
                      entry.running_descendant,
                      runningChildByParent.get(entry.ticket_id),
                    );
                    const entryLabel =
                      entry.running_descendant?.code ||
                      entry.ticket_code ||
                      entry.ticket_title ||
                      entry.ticket_id;
                    const hasHierarchy =
                      (entry.ticket_ancestry?.length ?? 0) > 1 ||
                      Boolean(entry.running_descendant);
                    return (
                      /*
                        ux-ok: this row's drag is reachable from the keyboard
                        through the `Move to slot {N}` / `Send to back of this
                        lane` items on its own `⋯` menu below, which perform the
                        same queueLanesApi.move the lane-card drop performs.
                        Rule 7 cannot see them: its drag-source branch accepts
                        only onKeyDown/onKeyUp/onKeyPress on this element
                        itself, and a key handler on a non-focusable <div> is
                        reachable by nothing.
                      */
                      <div
                        key={entry.entry_id}
                        className={`queue-lane-item${
                          busyEntryId === entry.entry_id ? ' is-busy' : ''
                        }`}
                        draggable
                        onDragStart={() => setDraggedEntry(entry)}
                        onDragEnd={() => setDraggedEntry(null)}
                        data-testid={`lane-entry-${entry.entry_id}`}
                      >
                        <span className="queue-lane-item-position">{entry.position}</span>
                        <div className="queue-lane-item-copy">
                          <TicketHierarchy
                            ancestry={entry.ticket_ancestry}
                            runningDescendant={entry.running_descendant}
                          />
                          {hasHierarchy ? null : (
                            <div className="queue-lane-item-title">
                              {entry.ticket_title || entry.ticket_id}
                            </div>
                          )}
                          <div className="queue-lane-item-sub">
                            {[
                              hasHierarchy ? null : entry.ticket_code,
                              entry.workspace_name,
                            ]
                              .filter(Boolean)
                              .join(' · ')}
                          </div>
                          <TicketStateChips
                            state={entry.ticket_state}
                            activity={entry.ticket_activity}
                          />
                          <LaneEntryTiming entry={entry} />
                        </div>
                        <LaneTicketMenu
                          label={entryLabel}
                          ticketId={entry.ticket_id}
                          runningChild={runningChild}
                          moveTargets={(lanes ?? []).map((target) => ({
                            slotNumber: target.slot_number,
                            label:
                              target.slot_number === lane.slot_number
                                ? 'Send to back of this lane'
                                : `Move to slot ${target.slot_number}`,
                            // A second Enter on a focused item must not fire
                            // the move twice; and the back of the lane it is
                            // already at the back of is a no-op.
                            disabled:
                              busyEntryId === entry.entry_id ||
                              (target.slot_number === lane.slot_number &&
                                entry.entry_id ===
                                  lane.waiting[lane.waiting.length - 1]?.entry_id),
                            onSelect: () =>
                              moveEntryToLane(entry, target.slot_number, entryLabel),
                          }))}
                        />
                        <IconCloseButton
                          disabled={busyEntryId === entry.entry_id}
                          aria-label={`Remove ${entry.ticket_code || entry.ticket_title} from slot ${lane.slot_number}`}
                          onClick={() =>
                            void runLaneAction(
                              () => queueLanesApi.remove(entry.entry_id),
                              entry.entry_id
                            )
                          }
                        />
                      </div>
                    );
                  })}
                  </div>
                </div>
              ) : null}

              <QueueSlotTicketPicker
                open={pickerOpenSlot === lane.slot_number}
                onOpenChange={(next) => setPickerOpenSlot(next ? lane.slot_number : null)}
                slotNumber={lane.slot_number}
                excludedTicketIds={claimedTicketIds}
                onPick={(ticket) =>
                  setPendingAdd({
                    ticketId: ticket.ticketId,
                    slotNumber: lane.slot_number,
                    workspaceSlug: ticket.workspaceSlug,
                    laneIsIdle: !lane.running,
                  })
                }
              />
            </div>
          </div>
        ))}
      </div>

      {/* After the lane grid and before the rail, in document order as in tab
          order: capacity is one shared line, so it is one band below the grid
          rather than a queue drawn under each slot. */}
      <QueueCapacityWaitBand waiters={waitingForCapacity ?? []} />

      {idle ? (
        <div className="queue-idle">
          {waitingCount
            ? `All lanes open — ${waitingCount} ${
                waitingCount === 1 ? 'run is' : 'runs are'
              } waiting for the machine, not for a lane.`
            : 'All lanes open — add a ticket to one to get started.'}
        </div>
      ) : null}

      <QueueAddToLaneModal
        request={pendingAdd}
        onClose={() => setPendingAdd(null)}
        onError={setLaneError}
      />
    </div>
  );
}
