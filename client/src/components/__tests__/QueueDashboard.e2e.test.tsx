/**
 * The queue dashboard shell: main column and side rail.
 *
 * Queue event toasts / inbox recording live in `queueNotifications` +
 * `QueueNotificationsHost` (app-wide), so they are covered there instead.
 */

import { screen, fireEvent, within } from '@testing-library/react';
// The rail's `Waiting for machine` tile labels itself with a router Link to
// /machine, which owns the lease, so this board no longer renders outside a
// router (lg-carry-product-3560, D11).
import { renderWithRouter as render } from '../../test/renderWithRouter';
import { QueueDashboard } from '../QueueDashboard';
import { useQueueStatus, type QueueStatusValue } from '../../state/QueueStatusContext';

jest.mock('../../state/QueueStatusContext', () => ({
  useQueueStatus: jest.fn(),
}));
jest.mock('../ParallelQueueVisualization', () => ({
  ParallelQueueVisualization: () => <div data-testid="queue-visualization" />,
}));
jest.mock('../QueueAdvancedControls', () => ({
  QueueAdvancedControls: () => <div data-testid="queue-controls" />,
}));
// Owns its own query and endpoint; covered by QueueGitAutomation.test.tsx.
jest.mock('../QueueGitAutomation', () => ({
  QueueGitAutomationList: () => <div data-testid="queue-git-automation" />,
}));
// The ticket board is its own panel with its own reads; this file renders no
// QueryClient, and the board is not what it is exercising.

jest.mock('../QueueHistoricalAnalytics', () => ({
  QueueHistoricalAnalytics: () => <div data-testid="queue-analytics" />,
}));

const mockUseQueueStatus = useQueueStatus as jest.MockedFunction<typeof useQueueStatus>;

const baseStatus: QueueStatusValue = {
  waitingForCapacity: [],
  activeRuns: [
    {
      run_id: 'run-1',
      ticket_id: 'ticket-1',
      ticket_title: 'Bootstrap vertical slice',
      agent_id: 'backend_implementer',
      agent_name: 'Backend Implementer',
      slot_number: 1,
      elapsed_seconds: 120,
      status: 'running',
      assigned_at: null,
      last_seen_at: null,
      // Not in a capacity line, which is the usual state (lg-carry-product-3560).
      capacity_wait: null,
    },
  ],
  queuedRuns: [
    {
      entry_id: 'entry-2',
      run_id: 'run-2',
      ticket_id: 'ticket-2',
      agent_id: 'test_designer',
      position: 1,
      wait_seconds: 300,
      estimated_start_at: new Date('2026-07-30T10:00:00Z').toISOString(),
    },
    {
      entry_id: 'entry-3',
      run_id: 'run-3',
      ticket_id: 'ticket-3',
      agent_id: 'test_designer',
      position: 2,
      wait_seconds: 600,
      estimated_start_at: new Date('2026-07-30T10:05:00Z').toISOString(),
    },
  ],
  stats: {
    max_concurrent: 3,
    active_count: 1,
    available_slots: 2,
    queued_count: 2,
    total_slots_occupied: 1,
    longest_wait_seconds: 0,
  },
  estimatedClearSeconds: 300,
  estimatedWaitSeconds: null,
  isWebSocket: true,
  error: null,
  failure: null,
  reload: async () => {},
  loading: false,
  // The whole dashboard is the shared slot pool — no per-workspace rail filter.
  workspaces: [{ id: 'ws-1', slug: 'loregarden', name: 'loregarden' }] as QueueStatusValue['workspaces'],
  workspacesLoading: false,
  lanes: [],
  onQueueEvent: jest.fn(() => () => {}),
};

const withStatus = (overrides: Partial<QueueStatusValue> = {}) => {
  mockUseQueueStatus.mockReturnValue({
    ...baseStatus,
    ...overrides,
  });
};

beforeEach(() => {
  jest.clearAllMocks();
  withStatus();
});

describe('layout', () => {
  test('renders the main panel and the side rail', () => {
    render(<QueueDashboard />);

    expect(screen.getByTestId('queue-visualization')).toBeInTheDocument();
    expect(screen.getByText('Queue status')).toBeInTheDocument();
  });

  test('does not render a page header — that lives in the topbar now', () => {
    render(<QueueDashboard />);

    expect(screen.queryByText('Queue Dashboard')).not.toBeInTheDocument();
  });
});

describe('tabs', () => {
  test('renders every tab', () => {
    render(<QueueDashboard />);

    expect(screen.getByText('Overview')).toBeInTheDocument();
    expect(screen.queryByText('Review')).not.toBeInTheDocument();
    expect(screen.getByText('Controls')).toBeInTheDocument();
    expect(screen.getByText('Analytics')).toBeInTheDocument();
  });

  test('switching to controls marks it active and mounts the panel', () => {
    render(<QueueDashboard />);

    const tab = screen.getByText('Controls');
    fireEvent.click(tab);

    expect(tab).toHaveClass('active');
    expect(screen.getByTestId('queue-controls')).toBeInTheDocument();
  });

  test('switching to analytics marks it active and mounts the panel', () => {
    render(<QueueDashboard />);

    const tab = screen.getByText('Analytics');
    fireEvent.click(tab);

    expect(tab).toHaveClass('active');
    expect(screen.getByTestId('queue-analytics')).toBeInTheDocument();
  });

  test('hides controls when showControls is false', () => {
    render(<QueueDashboard showControls={false} />);

    expect(screen.queryByText('Controls')).not.toBeInTheDocument();
  });

  test('hides analytics when showAnalytics is false', () => {
    render(<QueueDashboard showAnalytics={false} />);

    expect(screen.queryByText('Analytics')).not.toBeInTheDocument();
  });
});

describe('overview tiles', () => {
  test('shows the four queue-status tiles', () => {
    const { container } = render(<QueueDashboard />);

    const grid = within(container.querySelector('.queue-rail-grid')!);
    expect(grid.getByText('Total runs')).toBeInTheDocument();
    expect(grid.getByText('Utilization')).toBeInTheDocument();
    expect(grid.getByText('Active slots')).toBeInTheDocument();
    expect(grid.getByText('Queue depth')).toBeInTheDocument();
  });

  test('computes utilization and slot usage from stats', () => {
    const { container } = render(<QueueDashboard />);

    const grid = within(container.querySelector('.queue-rail-grid')!);
    expect(grid.getByText('33%')).toBeInTheDocument();
    expect(grid.getByText('1/3')).toBeInTheDocument();
  });

  test('follows the context when it changes', () => {
    const { container, rerender } = render(<QueueDashboard />);

    expect(within(container.querySelector('.queue-rail-grid')!).getByText('1/3'))
      .toBeInTheDocument();

    withStatus({ stats: { ...baseStatus.stats, active_count: 2 } });
    rerender(<QueueDashboard />);

    expect(within(container.querySelector('.queue-rail-grid')!).getByText('2/3'))
      .toBeInTheDocument();
  });
});

describe('resilience', () => {
  test('renders with empty queue data rather than throwing', () => {
    withStatus({
      activeRuns: [],
      queuedRuns: [],
      estimatedClearSeconds: null,
      estimatedWaitSeconds: null,
      isWebSocket: false,
    });

    expect(() => render(<QueueDashboard />)).not.toThrow();
    expect(screen.getByText(/All slots open/)).toBeInTheDocument();
  });
});
