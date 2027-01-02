/**
 * The runs that are waiting for the machine, not for a lane.
 *
 * ONE shared band below the lane grid, not a per-lane band and not a card in the
 * freed lane (D4). The reason is quoted from the surface that already solved it,
 * `DockerQueueBoard`: capacity is a single shared line, the next claim starts
 * wherever room appears, and drawing a queue under each slot would imply a
 * choice of line that does not exist. A ghost card in a freed lane would also
 * contradict AC1 on the very surface that has to demonstrate it — the lane
 * genuinely is available, and a newly queued orchestration is admitted into it.
 *
 * Not rendered at all when nothing is waiting (D11): 0 was measured as the usual
 * state, and a permanent empty pane on a surface kept open all day is noise for
 * something that matters about a tenth of the time. The count still lives in the
 * rail's `Waiting for machine` tile, which is what keeps the absence legible.
 *
 * No write action (prioritise, force-release, cancel): those live on /machine,
 * which owns the lease. Duplicating them here gives one lease two owners.
 */

import { AnimatePresence, m } from 'motion/react';
import { Link } from 'react-router-dom';

import { machinePath } from '../lib/appNavigation';
import { navigateToTicket } from '../lib/useAppNavigation';
import { DURATION, EASE_OUT } from '../lib/motionTokens';
import { describeCapacityWaiter } from '../lib/queueCapacityWait';
import type { CapacityWaiter } from '../lib/queueSocket';
import { LaneTicketMenu } from './QueueRunningSlot';
import { Button } from './ui/Button';

/**
 * Sorted by place in line, ascending.
 *
 * The measured peak is 7 concurrent lane-holding waiters, already above the
 * 6-lane ceiling. That is under REPEATED (12), so no grouping, and far under
 * LONG_LIST (50), so no filter — and a bespoke cap of one row per lane would
 * truncate exactly when this band matters most.
 */
export function QueueCapacityWaitBand({ waiters }: { waiters: CapacityWaiter[] }) {
  // The length guard IS this band's empty handling: 0 is the healthy state, and
  // the rail tile carries the count so "no band" never reads as a missing
  // feature. ux-ok: empty is the healthy state, measured 0 for ~90% of the
  // clock; the count is in the rail's Waiting for machine tile.
  const rows = [...waiters].sort((a, b) => a.place_in_line - b.place_in_line);

  return (
    <AnimatePresence>
      {rows.length ? (
        <m.section
          className="queue-capacity-band"
          aria-label="Waiting for machine capacity"
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0, transition: { duration: DURATION.med, ease: EASE_OUT } }}
          exit={{
            opacity: 0,
            y: 8,
            pointerEvents: 'none',
            transition: { duration: DURATION.fast, ease: EASE_OUT },
          }}
        >
          <div className="queue-capacity-band-head">
            <div className="queue-capacity-band-title">
              Waiting for the machine ({rows.length})
            </div>
            {/* No aria-live: the snapshot polls every five seconds, and
                announcing each poll is abuse of a screen reader. The count is
                reachable on demand here and in the rail tile. */}
            <div className="queue-capacity-band-hint">
              These runs hold no lane. They are in the machine&rsquo;s CPU and memory line, and
              take a lane back when their turn comes.
            </div>
          </div>

          <div className="queue-lane-scroller queue-capacity-band-rows">
            {rows.map((waiter) => (
              <div className="queue-capacity-row" key={waiter.lease_id}>
                <Button
                  variant="plain"
                  compact
                  className="queue-capacity-row-name"
                  onClick={() => navigateToTicket(waiter.ticket_id)}
                >
                  {waiter.ticket_title || waiter.ticket_code || waiter.ticket_id}
                </Button>
                {/* The pool is shared, so a row has to say whose work it is —
                    in its own element, because the row's state line is matched
                    as copy and a prefix would change what it says. */}
                {waiter.workspace_name ? (
                  <div className="queue-capacity-row-meta">{waiter.workspace_name}</div>
                ) : null}
                <div className="queue-capacity-row-sub">{describeCapacityWaiter(waiter)}</div>
                {/* Labelled by the ticket's CODE, not its title: the title is
                    the row's one primary action, and a second control carrying
                    the same name is two buttons answering to one thing. */}
                <LaneTicketMenu
                  label={waiter.ticket_code || waiter.ticket_id}
                  ticketId={waiter.ticket_id}
                />
              </div>
            ))}
          </div>

          <div className="queue-capacity-band-foot">
            {/* The authority on the host line, and the only place a lease is
                prioritised or force-released. One tab away, not a new
                destination. */}
            <Link className="queue-capacity-band-link" to={machinePath('capacity')}>
              Machine capacity
            </Link>
          </div>
        </m.section>
      ) : null}
    </AnimatePresence>
  );
}
