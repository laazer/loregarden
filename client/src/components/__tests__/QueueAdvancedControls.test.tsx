/**
 * Tests for QueueAdvancedControls component
 * Covers run selection, actions, bulk operations, and error handling
 */

import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { API_BASE } from '../../api/client';
import { QueueAdvancedControls } from '../QueueAdvancedControls';

describe('QueueAdvancedControls', () => {
  const mockActiveRuns = [
    {
      run_id: 'run-1',
      ticket_id: 'feature-123',
      slot_number: 1,
      elapsed_seconds: 60,
      status: 'running',
      agent_id: 'agent-1',
      assigned_at: null,
      last_seen_at: null,
      // Not in a capacity line, which is the usual state (lg-carry-product-3560).
      capacity_wait: null,
    },
  ];

  const mockQueuedRuns = [
    {
      entry_id: 'entry-2',
      run_id: 'run-2',
      ticket_id: 'feature-124',
      position: 1,
      estimated_start_at: new Date(Date.now() + 300_000).toISOString(),
      wait_seconds: 300,
      status: 'queued',
      agent_id: 'agent-2',
    },
    {
      entry_id: 'entry-3',
      run_id: 'run-3',
      ticket_id: 'feature-125',
      position: 2,
      estimated_start_at: new Date(Date.now() + 600_000).toISOString(),
      wait_seconds: 600,
      status: 'queued',
      agent_id: 'agent-3',
    },
  ];

  describe('Rendering', () => {
    test('renders control panel', () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      expect(screen.getByText('Queue Controls')).toBeInTheDocument();
    });

    test('displays active runs section', () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      expect(screen.getByText('Active Runs')).toBeInTheDocument();
      expect(screen.getByText('feature-123')).toBeInTheDocument();
    });

    test('displays queued runs section', () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      expect(screen.getByText('Queued Runs')).toBeInTheDocument();
      expect(screen.getByText('feature-124')).toBeInTheDocument();
      expect(screen.getByText('feature-125')).toBeInTheDocument();
    });

    test('shows empty state when no runs', () => {
      render(
        <QueueAdvancedControls
          activeRuns={[]}
          queuedRuns={[]}
        />
      );

      expect(screen.getByText('No active or queued runs')).toBeInTheDocument();
    });
  });

  describe('Run Selection', () => {
    test('toggles run selection with checkbox', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      fireEvent.click(checkboxes[0]);

      await waitFor(() => {
        expect(screen.getByText(/1 selected/)).toBeInTheDocument();
      });
    });

    test('displays selection count', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      fireEvent.click(checkboxes[0]);
      fireEvent.click(checkboxes[1]);

      await waitFor(() => {
        expect(screen.getByText(/2 selected/)).toBeInTheDocument();
      });
    });

    test('highlights selected runs', async () => {
      const { container } = render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      fireEvent.click(checkboxes[0]);

      await waitFor(() => {
        const selectedItems = container.querySelectorAll('.run-control-item.selected');
        expect(selectedItems.length).toBeGreaterThan(0);
      });
    });
  });

  describe('Per-Run Actions', () => {
    test('shows action buttons on toggle', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]);

      await waitFor(() => {
        expect(screen.getByText(/Promote/)).toBeInTheDocument();
      });
    });

    test('active run is read-only', () => {
      // Suspending or stopping an in-flight agent needs process control the
      // runtime doesn't have, so active runs expose no actions at all.
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={[]}
        />
      );

      expect(screen.getByText('feature-123')).toBeInTheDocument();
      expect(screen.queryByText(/Pause/)).not.toBeInTheDocument();
      expect(screen.queryByText(/Cancel/)).not.toBeInTheDocument();
      expect(screen.queryByLabelText('Toggle controls')).not.toBeInTheDocument();
      expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    });

    test('queued run shows promote/cancel actions', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]); // Queued run

      await waitFor(() => {
        expect(screen.getByText(/Promote/)).toBeInTheDocument();
        expect(screen.getByText(/Cancel/)).toBeInTheDocument();
      });
    });

    test('disables actions while processing', async () => {
      // Held open by the test, not by a 100ms timer: under load the timer
      // could settle before the disabled state was ever observed.
      let finish: () => void = () => {};
      const mockOnRunControl = jest.fn(
        () => new Promise<void>((resolve) => { finish = resolve; })
      );

      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
          onRunControl={mockOnRunControl}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]);

      const promoteButton = screen.getByText(/Promote/);
      fireEvent.click(promoteButton);

      await waitFor(() => {
        expect(promoteButton).toBeDisabled();
      });

      await act(async () => {
        finish();
      });
      // Once the action settles the row's controls close.
      expect(screen.queryByText(/Promote/)).toBeNull();
    });
  });

  describe('Bulk Actions', () => {
    test('shows bulk cancel button when runs selected', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      fireEvent.click(checkboxes[0]);

      await waitFor(() => {
        expect(screen.getByText(/Cancel Selected/)).toBeInTheDocument();
      });
    });

    test('bulk action includes selection count', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      fireEvent.click(checkboxes[0]);

      await waitFor(() => {
        expect(screen.getByText(/Cancel Selected \(1\)/)).toBeInTheDocument();
      });
    });

    test('clear selection button deselects all', async () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      fireEvent.click(checkboxes[0]);

      await waitFor(() => {
        expect(screen.getByText('Clear Selection')).toBeInTheDocument();
      });

      fireEvent.click(screen.getByText('Clear Selection'));

      await waitFor(() => {
        expect(screen.queryByText(/selected/)).not.toBeInTheDocument();
      });
    });
  });

  describe('Cancelling the selection', () => {
    const cancelled = () =>
      (global.fetch as jest.Mock).mock.calls.map(([url]) => String(url).replace(API_BASE, ''));
    const reply = (status: number, body: object) => ({
      ok: status < 400,
      status,
      statusText: '',
      json: () => Promise.resolve(body),
      text: () => Promise.resolve(JSON.stringify(body)),
    });
    const renderSelected = () => {
      const utils = render(
        <QueueAdvancedControls activeRuns={mockActiveRuns} queuedRuns={mockQueuedRuns} />
      );
      screen.getAllByRole('checkbox').forEach((box) => fireEvent.click(box));
      return utils;
    };

    test('cancels each selected run, then clears the selection', async () => {
      global.fetch = jest.fn().mockResolvedValue(reply(200, {}));
      renderSelected();

      fireEvent.click(screen.getByRole('button', { name: /Cancel Selected \(2\)/ }));

      await waitFor(() => expect(screen.queryByText(/selected/i)).not.toBeInTheDocument());
      expect(cancelled()).toEqual([
        '/api/parallel/queue/run-2/cancel',
        '/api/parallel/queue/run-3/cancel',
      ]);
    });

    test('says how many the server refused, and why', async () => {
      global.fetch = jest.fn().mockResolvedValue(reply(409, { detail: 'already running' }));
      renderSelected();

      fireEvent.click(screen.getByRole('button', { name: /Cancel Selected/ }));

      expect(
        await screen.findByText('Failed to cancel 2 of 2 run(s): already running')
      ).toBeInTheDocument();
    });

    test('leaves out a run that left the queue after it was selected', async () => {
      global.fetch = jest.fn().mockResolvedValue(reply(200, {}));
      const { rerender } = renderSelected();

      rerender(
        <QueueAdvancedControls activeRuns={mockActiveRuns} queuedRuns={[mockQueuedRuns[1]]} />
      );
      expect(screen.getByText('1 selected')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /Cancel Selected \(1\)/ }));

      await waitFor(() => expect(cancelled()).toEqual(['/api/parallel/queue/run-3/cancel']));
    });
  });

  describe('Error Handling', () => {
    test('displays error message on action failure', async () => {
      const mockOnRunControl = jest
        .fn()
        .mockRejectedValue(new Error('Failed to promote'));

      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
          onRunControl={mockOnRunControl}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]);

      const promoteButton = screen.getByText(/Promote/);
      fireEvent.click(promoteButton);

      await waitFor(() => {
        // Component surfaces the underlying error's own message verbatim
        expect(screen.getByText('Failed to promote')).toBeInTheDocument();
      });
    });

    test('dismiss error message', async () => {
      const mockOnRunControl = jest
        .fn()
        .mockRejectedValue(new Error('Failed'));

      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
          onRunControl={mockOnRunControl}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]);

      fireEvent.click(screen.getByText(/Promote/));

      await waitFor(() => {
        expect(screen.getByText(/Failed/)).toBeInTheDocument();
      });

      fireEvent.click(screen.getByLabelText('Dismiss error'));

      await waitFor(() => {
        expect(screen.queryByText(/Failed/)).not.toBeInTheDocument();
      });
    });
  });

  describe('API Integration', () => {
    test('calls onRunControl with correct parameters', async () => {
      const mockOnRunControl = jest.fn().mockResolvedValue(undefined);

      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
          onRunControl={mockOnRunControl}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]);

      fireEvent.click(screen.getByText(/Promote/));

      await waitFor(() => {
        expect(mockOnRunControl).toHaveBeenCalledWith('promote', 'run-2');
      });
    });

    test('a queued orchestration is promoted by its entry id', async () => {
      // `run_id` is "" until a lane reaches an orchestration entry, so sending
      // it named nothing and every Promote on a queued orchestration 404ed
      // (lg-carry-product-3508).
      const mockOnRunControl = jest.fn().mockResolvedValue(undefined);
      const laneEntries = [
        {
          entry_id: 'entry-lane-1',
          run_id: '',
          ticket_id: 'feature-200',
          position: 1,
          estimated_start_at: new Date(Date.now() + 300_000).toISOString(),
          wait_seconds: 300,
          status: 'queued',
          agent_id: 'planner',
        },
      ];

      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={laneEntries}
          onRunControl={mockOnRunControl}
        />
      );

      fireEvent.click(screen.getAllByLabelText('Toggle controls')[0]);
      fireEvent.click(screen.getByText(/Promote/));

      await waitFor(() => {
        expect(mockOnRunControl).toHaveBeenCalledWith('promote', 'entry-lane-1');
      });
    });

    test('default to fetch API if no handler provided', async () => {
      const mockFetch = jest.fn().mockResolvedValue({
        ok: true,
        json: () => Promise.resolve({}),
      });
      global.fetch = mockFetch;

      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      fireEvent.click(toggleButtons[0]);

      fireEvent.click(screen.getByText(/Promote/));

      await waitFor(() => {
        expect(mockFetch).toHaveBeenCalledWith(
          `${API_BASE}/api/parallel/queue/run-2/promote`,
          expect.any(Object)
        );
      });
    });
  });

  describe('Accessibility', () => {
    test('checkboxes have accessible labels', () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const checkboxes = screen.getAllByRole('checkbox');
      checkboxes.forEach((checkbox) => {
        expect(checkbox).toHaveAttribute('aria-label');
      });
    });

    test('toggle buttons have aria-expanded', () => {
      render(
        <QueueAdvancedControls
          activeRuns={mockActiveRuns}
          queuedRuns={mockQueuedRuns}
        />
      );

      const toggleButtons = screen.getAllByLabelText('Toggle controls');
      toggleButtons.forEach((btn) => {
        expect(btn).toHaveAttribute('aria-expanded');
      });
    });
  });
});
