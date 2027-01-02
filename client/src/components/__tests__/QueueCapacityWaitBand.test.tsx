/**
 * The lane board says which of the two a parked lane is — AC10, decisions D1–D16.
 *
 * The sighting cost a live run because the board answered half the question:
 * slot 5 read `status: running`, `run_id: ""`, `last_seen_at: null` and an
 * unmoved cursor for 64 minutes — the dead-lane shape — while the run was 9th in
 * line for a 0.5-cpu host lease. The second half has to be on the screen, not in
 * `data/dev-server/server.log`.
 *
 * Run shapes come from the recorded production scenario
 * (`client/src/test/fixtures/prod-shape/parallel-status.json`, written by
 * `server/tests/test_prod_shape_lanes.py`), with `capacity_wait` layered on.
 * The fixture's own CALIBRATION holds ZERO waiting rows — the live database held
 * none when it was measured — so the waiting shape is layered here deliberately
 * and the ui-design stage's hold stands: a person re-records the scenario with a
 * capacity-waiting run in it before the fixture itself carries one.
 *
 * Volume is the measured peak: 7 concurrent lane-holding waiters over 30 days,
 * already above the 6-lane ceiling, which is why D3 refused a 6-row cap. Under
 * REPEATED (12), so no grouping; far under LONG_LIST (50), so no filter.
 *
 * Copy is quoted from the design's `copy_table` rather than paraphrased: two
 * vocabularies for one line means the two tabs of the same page can disagree
 * about the same lease.
 */

import { screen, within } from '@testing-library/react';
import { renderWithRouter as render } from '../../test/renderWithRouter';
import { ParallelQueueVisualization } from '../ParallelQueueVisualization';
import { QueueDashboard } from '../QueueDashboard';
import { api } from '../../api/client';
import { useQueueStatus, type QueueStatusValue } from '../../state/QueueStatusContext';
import { runStatusLabel } from '../../lib/ticketStates';
import type { ActiveRun } from '../../lib/queueSocket';
import parallelStatus from '../../test/fixtures/prod-shape/parallel-status.json';

jest.mock('../../state/QueueStatusContext', () => ({
  useQueueStatus: jest.fn(),
}));

jest.mock('../../lib/queueLanesApi', () => ({
  queueLanesApi: {
    add: jest.fn(),
    remove: jest.fn(),
    move: jest.fn(),
    dismiss: jest.fn(),
    dismissLane: jest.fn(),
  },
}));

jest.mock('../../api/client', () => ({
  api: { tickets: jest.fn() },
}));

jest.mock('../../lib/useAppNavigation', () => ({
  navigateToTicket: jest.fn(),
}));

jest.mock('../QueueSlotTicketPicker', () => ({
  QueueSlotTicketPicker: ({ slotNumber }: { slotNumber: number }) => (
    <button type="button">Add ticket to slot {slotNumber}</button>
  ),
}));

jest.mock('../QueueAddToLaneModal', () => ({
  QueueAddToLaneModal: () => null,
}));

const mockUseQueueStatus = useQueueStatus as jest.MockedFunction<typeof useQueueStatus>;
const mockTickets = api.tickets as jest.MockedFunction<typeof api.tickets>;

/** The recorded shapes the production scenario builds. */
const recorded = (parallelStatus as { active_runs: ActiveRun[] }).active_runs;

/** D6's object, as `build_queue_status` emits it. */
const capacityWait = (overrides: Record<string, unknown> = {}) => ({
  pool: 'host',
  place_in_line: 3,
  ahead: 2,
  waiting_seconds: 300,
  estimated_wait_seconds: 900,
  estimated_wait_low_seconds: 540,
  estimated_wait_high_seconds: 2700,
  estimate_basis: 'observed_holds',
  cpus: 0.5,
  memory_mb: 512,
  lease_id: 'lease-a',
  poll_stalled: false,
  ...overrides,
});

/** A row of the top-level `waiting_for_capacity` list: a waiter holding no lane. */
const waiter = (n: number, overrides: Record<string, unknown> = {}) => ({
  orchestration_run_id: `orch-${n}`,
  ticket_id: `ticket-uuid-${n}`,
  ticket_title: `Carry a product ${n}`,
  ticket_code: `LG-${300 + n}`,
  workspace_name: 'loregarden',
  returns_to_slot: n,
  ...capacityWait({ place_in_line: n, ahead: n - 1, lease_id: `lease-${n}` }),
  ...overrides,
});

const lanes = (count: number, running: (ActiveRun | null)[] = []) =>
  Array.from({ length: count }, (_, n) => ({
    slot_number: n + 1,
    running: running[n] ?? null,
    waiting: [],
  }));

const withStatus = (overrides: Record<string, unknown> = {}) => {
  mockUseQueueStatus.mockReturnValue({
    activeRuns: [],
    queuedRuns: [],
    lanes: lanes(6),
    waitingForCapacity: [],
    stats: {
      max_concurrent: 6,
      active_count: 0,
      available_slots: 6,
      queued_count: 0,
      total_slots_occupied: 0,
      longest_wait_seconds: 0,
    },
    estimatedClearSeconds: null,
    estimatedWaitSeconds: null,
    isWebSocket: true,
    loading: false,
    error: null,
    failure: null,
    workspaces: [],
    workspacesLoading: false,
    reload: jest.fn(),
    onQueueEvent: jest.fn(() => () => {}),
    ...overrides,
  } as unknown as QueueStatusValue);
};

const band = () => screen.queryByRole('region', { name: /waiting for machine capacity/i });

beforeEach(() => {
  jest.clearAllMocks();
  mockTickets.mockReturnValue(new Promise(() => {}));
  withStatus();
});

describe('D4 — one shared band below the lane grid', () => {
  it('draws a single band, not one per lane', () => {
    withStatus({ waitingForCapacity: [waiter(1), waiter(2), waiter(3)] });

    render(<ParallelQueueVisualization />);

    expect(
      screen.getAllByRole('region', { name: /waiting for machine capacity/i })
    ).toHaveLength(1);
  });

  it('sits after the lane grid in document order', () => {
    // D14: tab order is lane grid, then band, then rail. Capacity is one shared
    // line, so a queue drawn under each slot would imply a choice of line that
    // does not exist (DockerQueueBoard's own words).
    withStatus({ waitingForCapacity: [waiter(1)] });

    const { container } = render(<ParallelQueueVisualization />);

    const grid = container.querySelector('.queue-slot-grid');
    const section = band();
    expect(grid).not.toBeNull();
    expect(section).not.toBeNull();
    expect(grid!.compareDocumentPosition(section!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('names the count in its heading', () => {
    withStatus({ waitingForCapacity: [waiter(1), waiter(2), waiter(3)] });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByText(/Waiting for the machine \(3\)/)).toBeInTheDocument();
  });

  it('says what a row in it means', () => {
    withStatus({ waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    expect(
      within(band()!).getByText(/These runs hold no lane\./i)
    ).toBeInTheDocument();
  });
});

describe('D11 — hidden when empty, counted in the rail', () => {
  it('renders no band when nothing is waiting', () => {
    // 0 is the healthy state and was measured as the usual one. A permanent
    // empty pane on an all-day surface is noise for a state that matters about
    // a tenth of the time.
    withStatus({ waitingForCapacity: [] });

    render(<ParallelQueueVisualization />);

    expect(band()).toBeNull();
  });

  it('keeps the absence legible in the rail tile', () => {
    // The 0 in the tile is what stops "empty" reading as an error or as a
    // missing feature. The label is a link to /machine, which owns the lease.
    withStatus({ waitingForCapacity: [] });

    render(<QueueDashboard />);

    const tile = screen.getByText('Waiting for machine').closest('.queue-rail-tile');
    expect(tile).not.toBeNull();
    expect(within(tile as HTMLElement).getByText('0')).toBeInTheDocument();
  });

  it('counts the waiters in the rail tile', () => {
    withStatus({ waitingForCapacity: [waiter(1), waiter(2)] });

    render(<QueueDashboard />);

    const tile = screen.getByText('Waiting for machine').closest('.queue-rail-tile');
    expect(within(tile as HTMLElement).getByText('2')).toBeInTheDocument();
  });
});

describe('D5, D9 — a freed lane and the copy that was true before it', () => {
  it('a lane whose run yielded still reads Available', () => {
    // AC1 is precisely that a newly queued orchestration is admitted into it. A
    // ghost card in a free lane would contradict AC1 on the very surface that
    // has to demonstrate it.
    withStatus({ waitingForCapacity: [waiter(5)] });

    const { container } = render(<ParallelQueueVisualization />);

    const lane = container.querySelector('[data-testid="slot-5"]');
    expect(lane).not.toBeNull();
    expect(within(lane as HTMLElement).getByText('Available')).toBeInTheDocument();
    expect(
      within(lane as HTMLElement).getByText('Idle · add a ticket to start one')
    ).toBeInTheDocument();
  });

  it('corrects "All lanes open" when runs are waiting for the machine', () => {
    // `idle` is computed from lanes alone, which becomes FALSE once lanes are
    // freed while runs wait for the machine: seven parked runs and six empty
    // lanes would have printed "add a ticket to one to get started".
    withStatus({ waitingForCapacity: [waiter(1), waiter(2), waiter(3)] });

    render(<ParallelQueueVisualization />);

    expect(
      screen.getByText('All lanes open — 3 runs are waiting for the machine, not for a lane.')
    ).toBeInTheDocument();
    expect(screen.queryByText(/add a ticket to one to get started/i)).toBeNull();
  });

  it('keeps the original idle copy when nothing is waiting either', () => {
    withStatus({ waitingForCapacity: [] });

    render(<ParallelQueueVisualization />);

    expect(
      screen.getByText('All lanes open — add a ticket to one to get started.')
    ).toBeInTheDocument();
  });
});

describe('D6, D8 — what a row says', () => {
  it('gives place in line, how long, the likely range and where it returns', () => {
    withStatus({
      waitingForCapacity: [
        waiter(3, { waiting_seconds: 300, returns_to_slot: 5 }),
      ],
    });

    render(<ParallelQueueVisualization />);

    expect(
      within(band()!).getByText(/3rd in line · waiting 5m · likely 9m–45m · will return to slot 5/)
    ).toBeInTheDocument();
  });

  it('says a head-of-line wait starts now rather than "0s–0s"', () => {
    // Seen on a snapshot of the live database: the estimator answers 0 for a
    // waiter the pool already has room for, and the arithmetic rendering of
    // that was "likely 0s–0s", which is not an answer to when it starts.
    withStatus({
      waitingForCapacity: [
        waiter(1, { estimated_wait_low_seconds: 0, estimated_wait_high_seconds: 0 }),
      ],
    });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByText(/likely now/)).toBeInTheDocument();
    expect(within(band()!).queryByText(/0s–0s/)).toBeNull();
  });

  it('says the start time is unknown rather than inventing one', () => {
    // `null` is "nothing on record can predict this", which the board renders as
    // unknown rather than substituting a constant — run_duration_stats' rule.
    withStatus({
      waitingForCapacity: [
        waiter(3, {
          estimated_wait_seconds: null,
          estimated_wait_low_seconds: null,
          estimated_wait_high_seconds: null,
        }),
      ],
    });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByText(/start time unknown/)).toBeInTheDocument();
  });

  it('says no lane held when the run never had one', () => {
    withStatus({ waitingForCapacity: [waiter(3, { returns_to_slot: null })] });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByText(/no lane held/)).toBeInTheDocument();
    expect(within(band()!).queryByText(/will return to slot/)).toBeNull();
  });

  it('says a waiter has stopped polling', () => {
    // Age alone cannot tell a stuck waiter from a patient one at the back of a
    // long line; whether its polls stopped can.
    withStatus({
      waitingForCapacity: [waiter(3, { waiting_seconds: 1860, poll_stalled: true })],
    });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByText(/not polling — may be dropped/)).toBeInTheDocument();
  });
});

describe('D7 — the field is on the lane card too', () => {
  it('a lane holding a capacity-waiting run reads as waiting, not as elapsed', () => {
    // The plan's own named half-working mode: a process where no yielder is
    // installed. There the run still holds its lane for the whole wait, and
    // without this the lane is indistinguishable from a dead one — which is the
    // defect, silently.
    const running = {
      ...recorded[0]!,
      slot_number: 1,
      status: 'running',
      elapsed_seconds: 3840,
      capacity_wait: capacityWait({ place_in_line: 9, ahead: 8 }),
    } as unknown as ActiveRun;
    withStatus({ activeRuns: [running], lanes: lanes(6, [running]) });

    render(<ParallelQueueVisualization />);

    expect(
      screen.getByText(/Waiting for the machine · 9th in line · likely 9m–45m/)
    ).toBeInTheDocument();
  });

  it('a lane with no capacity wait is untouched', () => {
    const running = {
      ...recorded[0]!,
      slot_number: 1,
      status: 'running',
      elapsed_seconds: 120,
      capacity_wait: null,
    } as unknown as ActiveRun;
    withStatus({ activeRuns: [running], lanes: lanes(6, [running]) });

    render(<ParallelQueueVisualization />);

    expect(screen.getByText(/elapsed/)).toBeInTheDocument();
    expect(screen.queryByText(/Waiting for the machine/)).toBeNull();
  });

  it('branches on capacity_wait, not on a missing last_seen_at', () => {
    // AC5's reader branch, as one payload holding both shapes: slot 1 is waiting
    // for the machine, slot 2 is a driver that is gone. Before the field they
    // were the same card, which is how a run 9th in line was settled
    // `succeeded`.
    const waitingRun = {
      ...recorded[0]!,
      run_id: '',
      slot_number: 1,
      status: 'running',
      last_seen_at: null,
      capacity_wait: capacityWait({ place_in_line: 9, ahead: 8 }),
    } as unknown as ActiveRun;
    const goneRun = {
      ...recorded[0]!,
      run_id: '',
      ticket_id: 'ticket-uuid-gone',
      ticket_title: 'Its driver walked away',
      slot_number: 2,
      status: 'running',
      last_seen_at: null,
      capacity_wait: null,
    } as unknown as ActiveRun;
    withStatus({
      activeRuns: [waitingRun, goneRun],
      lanes: lanes(6, [waitingRun, goneRun]),
    });

    const { container } = render(<ParallelQueueVisualization />);

    const one = container.querySelector('[data-testid="slot-1"]') as HTMLElement;
    const two = container.querySelector('[data-testid="slot-2"]') as HTMLElement;
    expect(within(one).getByText(/Waiting for the machine/)).toBeInTheDocument();
    expect(within(two).queryByText(/Waiting for the machine/)).toBeNull();
  });
});

describe('D2, D14 — one primary action per row, and the way out', () => {
  it('the ticket name is the row\'s action', () => {
    withStatus({ waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    expect(
      within(band()!).getByRole('button', { name: /Carry a product 1/ })
    ).toBeInTheDocument();
  });

  it('links to the board that owns the lease', () => {
    // /machine is the authority on the host line and the only place a lease is
    // prioritised or force-released. One tab away, not a new destination.
    withStatus({ waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByRole('link', { name: 'Machine capacity' })).toHaveAttribute(
      'href',
      '/machine'
    );
  });

  it('offers no write action — those belong to the lease\'s owner', () => {
    // Duplicating prioritise / force-release / cancel here gives one lease two
    // owners (accepted_limits).
    withStatus({ waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    const labels = within(band()!)
      .getAllByRole('button')
      .map((node) => node.textContent ?? '');
    expect(labels.join(' ')).not.toMatch(/prioriti|force.release|cancel/i);
  });
});

describe('D3, D13 — volume and the in-flight state', () => {
  it('draws the measured peak of seven without grouping or a filter', () => {
    // 7 concurrent lane-holding waiters was the 30-day peak. Under REPEATED
    // (12), so no grouping; far under LONG_LIST (50), so no filter.
    withStatus({
      waitingForCapacity: Array.from({ length: 7 }, (_, n) => waiter(n + 1)),
    });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getAllByRole('button', { name: /Carry a product/ })).toHaveLength(7);
    expect(within(band()!).queryByRole('searchbox')).toBeNull();
  });

  it('sorts by place in line', () => {
    withStatus({ waitingForCapacity: [waiter(3), waiter(1), waiter(2)] });

    render(<ParallelQueueVisualization />);

    const names = within(band()!)
      .getAllByRole('button', { name: /Carry a product/ })
      .map((node) => node.textContent);
    expect(names).toEqual([
      expect.stringContaining('Carry a product 1'),
      expect.stringContaining('Carry a product 2'),
      expect.stringContaining('Carry a product 3'),
    ]);
  });

  it('keeps a granted row until its run appears in a lane', () => {
    // Removing it on grant opens a window in which a live run is on no surface
    // at all, which is strictly worse than the defect being fixed.
    withStatus({
      waitingForCapacity: [waiter(1, { place_in_line: 0, ahead: 0, reclaiming: true })],
    });

    render(<ParallelQueueVisualization />);

    expect(within(band()!).getByText('Starting — taking a lane back')).toBeInTheDocument();
  });
});

describe('D6 — no new run status', () => {
  it('adds no value to RUN_STATUS_LABELS', () => {
    // A status string is also read by the reclamation predicate, which AC8
    // pins. A run waiting for the machine is not a new run status: it is a run
    // with a lease claim.
    expect(runStatusLabel('waiting_for_capacity')).toBe('waiting_for_capacity');
    expect(runStatusLabel('capacity_wait')).toBe('capacity_wait');
  });
});

describe('D10, D12, D15 — the states it does NOT add', () => {
  it('shows no skeleton or spinner of its own while the snapshot loads', () => {
    // The band renders from the same queue snapshot as the lane grid, which
    // already has its skeleton, and a local read is under SKELETON_WAIT_MS.
    withStatus({ loading: true, waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    const section = band();
    if (section) {
      expect(section.querySelector('[class*="skeleton"]')).toBeNull();
      expect(section.querySelector('[role="progressbar"]')).toBeNull();
    }
  });

  it('adds no error path of its own', () => {
    // A failed snapshot read is the board's, through garden/GardenState
    // LoadFailed with its own Retry; a failed lane action stays on the existing
    // queue-inline-error. recovery_destination is /machine.
    withStatus({ error: 'boom', failure: new Error('boom'), waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    const section = band();
    if (section) {
      expect(within(section).queryByRole('alert')).toBeNull();
      expect(within(section).queryByRole('button', { name: /retry/i })).toBeNull();
    }
  });

  it('loops no animation', () => {
    // The wait has a number — place in line plus the forecast range — so a
    // shimmer says nothing the text does not, and motion_v1 allows a loop only
    // while something is in progress and never ambient on a surface kept open
    // all day.
    withStatus({ waitingForCapacity: [waiter(1), waiter(2)] });

    const { container } = render(<ParallelQueueVisualization />);

    const section = band();
    expect(section).not.toBeNull();
    expect(section!.querySelector('.queue-slot-bar--indeterminate')).toBeNull();
    expect(container.querySelectorAll('[class*="--indeterminate"]')).toHaveLength(0);
  });

  it('announces nothing on a poll', () => {
    // The snapshot polls every 5 seconds; announcing each poll is abuse of a
    // screen reader. The count is reachable on demand in the heading and tile.
    withStatus({ waitingForCapacity: [waiter(1)] });

    render(<ParallelQueueVisualization />);

    expect(band()!.querySelector('[aria-live]')).toBeNull();
  });
});
