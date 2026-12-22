import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { TicketDetailsModal } from '../TicketDetailsModal';
import * as apiClient from '../../api/client';

/**
 * Test suite for TicketDetailsModal component.
 *
 * Spec reference: 16-modal-with-ticket-details
 * Feature: Ticket pane should include a button that opens a modal with full ticket details
 */

describe('TicketDetailsModal', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
      },
    });
  });

  // Helper function to render component with query client
  const renderWithQueryClient = (component: React.ReactElement) => {
    return render(
      <QueryClientProvider client={queryClient}>
        {component}
      </QueryClientProvider>
    );
  };

  describe('Closed State', () => {
    it('should render nothing when modal is closed', () => {
      const ticket = createMockTicket({ id: 'ticket-1', title: 'Test Ticket' });
      renderWithQueryClient(<TicketDetailsModal ticket={ticket} isOpen={false} onClose={() => {}} />);

      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('should not render when ticket is null without loading or error', () => {
      renderWithQueryClient(<TicketDetailsModal ticket={null} isOpen={true} onClose={() => {}} />);

      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('should show loading state when ticket is null but loading', () => {
      renderWithQueryClient(
        <TicketDetailsModal ticket={null} isOpen={true} onClose={() => {}} isLoading={true} />
      );

      expect(screen.getByText(/loading ticket details/i)).toBeInTheDocument();
    });
  });

  describe('Modal Opening and Closing', () => {
    it('should open modal when isOpen is true', async () => {
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      await waitFor(() => {
        expect(screen.getByRole('dialog')).toBeInTheDocument();
      });
    });

    it('should close modal when close button is clicked', async () => {
      // SPEC: Modal should close when user clicks close button
      const onClose = jest.fn();
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
      );

      const closeButton = screen.getByRole('button', { name: /^Close$/i });
      fireEvent.click(closeButton);

      expect(onClose).toHaveBeenCalled();
    });

    it('should close modal when escape key is pressed', async () => {
      // SPEC: Modal should close when user presses escape key
      const onClose = jest.fn();
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
      );

      const dialog = screen.getByRole('dialog');
      fireEvent.keyDown(dialog, { key: 'Escape' });

      expect(onClose).toHaveBeenCalled();
    });

    it('closes with the newest onClose, and on Escape only', () => {
      const stale = jest.fn();
      const onClose = jest.fn();
      const ticket = createMockTicket();
      const { rerender } = renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={stale} />
      );
      rerender(
        <QueryClientProvider client={queryClient}>
          <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
        </QueryClientProvider>
      );

      const button = screen.getByRole('button', { name: /^Close$/i });
      for (const key of ['Enter', ' ', 'Tab']) fireEvent.keyDown(button, { key });
      expect(onClose).not.toHaveBeenCalled();

      fireEvent.keyDown(button, { key: 'Escape' });
      expect(onClose).toHaveBeenCalledTimes(1);
      expect(stale).not.toHaveBeenCalled();
    });

    it('should close modal when overlay/backdrop is clicked', async () => {
      // SPEC: Modal should close when user clicks outside the modal
      const onClose = jest.fn();
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
      );

      const backdrop = screen.getByTestId('modal-backdrop');
      fireEvent.click(backdrop);

      expect(onClose).toHaveBeenCalled();
    });

    it('should not close modal when clicking inside modal content', async () => {
      // SPEC: Modal should remain open when clicking modal content (not overlay)
      const onClose = jest.fn();
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
      );

      const modalContent = screen.getByTestId('modal-content');
      fireEvent.click(modalContent);

      expect(onClose).not.toHaveBeenCalled();
    });
  });

  describe('Ticket Details Display', () => {
    const openEditor = () => fireEvent.click(screen.getByRole('button', { name: /^edit$/i }));

    it('should display ticket title', () => {
      // SPEC: Modal should show ticket title prominently
      const ticket = createMockTicket({ title: 'Important Feature' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByRole('heading', { name: 'Important Feature' })).toBeInTheDocument();
    });

    it('shows markup in a ticket as text, never as an element that runs', () => {
      const markup = '<img src="x" onerror="alert(1)"><script>alert(2)</script>';
      renderWithQueryClient(
        <TicketDetailsModal
          ticket={createMockTicket({ title: markup, description: markup, acceptance_criteria: [markup] })}
          isOpen={true}
          onClose={() => {}}
        />
      );

      expect(screen.getByRole('heading', { name: markup })).toBeInTheDocument();
      expect(document.querySelector('[onerror], script')).toBeNull();
    });

    it('should display ticket ID', () => {
      // SPEC: Modal should display the ticket external ID for reference
      const ticket = createMockTicket({ external_id: '16-modal-with-ticket-details' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('16-modal-with-ticket-details')).toBeInTheDocument();
    });

    it('should display ticket description', () => {
      // SPEC: Modal should display full ticket description
      const ticket = createMockTicket({ description: 'This is the full description of the ticket.' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('This is the full description of the ticket.')).toBeInTheDocument();
    });

    it('should allow editing title and description and save changes', async () => {
      const onSave = jest.fn().mockResolvedValue(undefined);
      const ticket = createMockTicket({ title: 'Original title', description: 'Original description' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={onSave} />
      );
      openEditor();

      fireEvent.change(screen.getByDisplayValue('Original title'), { target: { value: 'Updated title' } });
      fireEvent.change(screen.getByDisplayValue('Original description'), {
        target: { value: 'Updated description' },
      });

      fireEvent.click(screen.getByRole('button', { name: /save changes/i }));

      await waitFor(() => {
        expect(onSave).toHaveBeenCalledWith({
          title: 'Updated title',
          description: 'Updated description',
          acceptanceCriteria: [],
          acceptanceCriterionIds: [],
          checkedAcceptanceCriteria: [],
          tags: [],
          state: 'in_progress',
          priority: 1,
          // The draft carries what it was seeded from, so the caller diffs
          // against the row the operator read rather than against whatever the
          // ticket query last refetched.
          seed: {
            revision: 1,
            fields: {
              title: 'Original title',
              description: 'Original description',
              acceptanceCriteria: [],
              acceptanceCriterionIds: [],
              checkedAcceptanceCriteria: [],
              tags: [],
              state: 'in_progress',
              priority: 1,
            },
          },
        });
      });
    });

    it('should allow editing state and priority and save changes', async () => {
      const onSave = jest.fn().mockResolvedValue(undefined);
      const ticket = createMockTicket({ state: 'backlog', priority: 3 });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={onSave} />
      );
      openEditor();

      fireEvent.change(screen.getByLabelText('State'), { target: { value: 'in_progress' } });
      fireEvent.change(screen.getByLabelText('Priority'), { target: { value: '1' } });

      fireEvent.click(screen.getByRole('button', { name: /save changes/i }));

      await waitFor(() => {
        expect(onSave).toHaveBeenCalledWith(
          expect.objectContaining({ state: 'in_progress', priority: 1 })
        );
      });
    });

    it('should disable save when title is empty', () => {
      const onSave = jest.fn();
      const ticket = createMockTicket({ title: 'Original title' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={onSave} />
      );
      openEditor();

      fireEvent.change(screen.getByDisplayValue('Original title'), { target: { value: '   ' } });

      expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
    });

    it('should load acceptance criteria into the editor, one field per criterion', () => {
      // SPEC: Criteria are editable here — the API accepts them but nothing else does.
      const ticket = createMockTicket({
        acceptance_criteria: [
          'Criterion 1: User can click button',
          'Criterion 2: Modal appears with details',
          'Criterion 3: Modal can be closed',
        ],
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={jest.fn()} />
      );
      openEditor();

      expect(screen.getByLabelText('Criterion 1')).toHaveValue('Criterion 1: User can click button');
      expect(screen.getByLabelText('Criterion 2')).toHaveValue('Criterion 2: Modal appears with details');
      expect(screen.getByLabelText('Criterion 3')).toHaveValue('Criterion 3: Modal can be closed');
    });

    it('should save edited acceptance criteria as a trimmed list', async () => {
      const onSave = jest.fn().mockResolvedValue(undefined);
      const ticket = createMockTicket({ acceptance_criteria: ['Original criterion'] });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={onSave} />
      );
      openEditor();

      fireEvent.change(screen.getByLabelText('Criterion 1'), { target: { value: '  First  ' } });
      fireEvent.click(screen.getByRole('button', { name: /add criterion/i }));
      fireEvent.change(screen.getByLabelText('Criterion 2'), { target: { value: '  Second  ' } });
      fireEvent.click(screen.getByRole('button', { name: /add criterion/i }));
      fireEvent.click(screen.getByRole('button', { name: /save changes/i }));

      await waitFor(() => {
        expect(onSave).toHaveBeenCalledWith(
          expect.objectContaining({ acceptanceCriteria: ['First', 'Second'] })
        );
      });
    });

    it('should offer the editor on a ticket that has no criteria yet', () => {
      // The gap that mattered: criteria were unreachable once a ticket existed
      // without them, so there was nowhere to add the first one.
      const ticket = createMockTicket({ acceptance_criteria: [] });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={jest.fn()} />
      );
      openEditor();

      fireEvent.click(screen.getByRole('button', { name: /add criterion/i }));

      expect(screen.getByLabelText('Criterion 1')).toHaveValue('');
    });

    it('should not enable save when only whitespace changes in the criteria editor', () => {
      const ticket = createMockTicket({ acceptance_criteria: ['Only criterion'] });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} onSave={jest.fn()} />
      );
      openEditor();

      fireEvent.change(screen.getByLabelText('Criterion 1'), { target: { value: '  Only criterion  ' } });
      fireEvent.click(screen.getByRole('button', { name: /add criterion/i }));

      expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
    });

    it('should display ticket state badge', () => {
      // SPEC: Modal should show current ticket state
      const ticket = createMockTicket({ state: 'in_progress' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText(/in progress|in_progress/i)).toBeInTheDocument();
    });

    it('should display workflow stage information', () => {
      // SPEC: Modal should show current workflow stage if applicable
      const ticket = createMockTicket({
        workflow_stage_name: 'Test Design',
        workflow_stage_key: 'test_design',
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('Test Design')).toBeInTheDocument();
    });

    it('should display priority information', () => {
      // SPEC: Modal should display ticket priority
      const ticket = createMockTicket({ priority: 2 });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('Priority: P2 — Medium')).toBeInTheDocument();
    });

    it('should display work item type', () => {
      // SPEC: Modal should show the work item type (feature, task, bug, etc.)
      const ticket = createMockTicket({ work_item_type: 'feature' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText(/feature|feature type/i)).toBeInTheDocument();
    });

    it('should display blocking issues when present', () => {
      // SPEC: Modal should display any blocking issues that prevent progress
      const ticket = createMockTicket({
        blocking_issues: 'Cannot proceed without API approval',
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('Cannot proceed without API approval')).toBeInTheDocument();
    });

    it('should not display blocking issues section when empty', () => {
      // SPEC: Don't show blocking issues section if none exist
      const ticket = createMockTicket({ blocking_issues: '' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.queryByText(/blocking/i)).not.toBeInTheDocument();
    });

    it('should display revision number', () => {
      // SPEC: Modal should show revision for audit purposes
      const ticket = createMockTicket({ revision: 5 });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText(/revision|rev|v/i)).toBeInTheDocument();
    });

    it('should display last updated information', () => {
      // SPEC: Modal should show who last updated the ticket and when
      const ticket = createMockTicket({ last_updated_by: 'alice@example.com' });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('Last updated by')).toBeInTheDocument();
      expect(screen.getByText('alice@example.com')).toBeInTheDocument();
    });

    it('should display stages list if workflow present', () => {
      // SPEC: Modal should show workflow stages if this is a workflow item
      const ticket = createMockTicket({
        stages: [
          { key: 'planning', name: 'Planning', status: 'done', agent_id: '', skill_name: '', optional: false, note: '', stage_type: '', agents: [] },
          { key: 'implementation', name: 'Implementation', status: 'running', agent_id: '', skill_name: '', optional: false, note: '', stage_type: '', agents: [] },
          { key: 'testing', name: 'Testing', status: 'pending', agent_id: '', skill_name: '', optional: false, note: '', stage_type: '', agents: [] },
        ],
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText('Planning')).toBeInTheDocument();
      expect(screen.getByText('Implementation')).toBeInTheDocument();
      expect(screen.getByText('Testing')).toBeInTheDocument();
    });
  });

  describe('Artifacts Display', () => {
    it('should display diff artifact if present', () => {
      // SPEC: Modal should show code changes if diff artifact exists
      const ticket = createMockTicket({
        artifacts: {
          diff: {
            file: 'src/components/Button.tsx',
            add: '5',
            del: '2',
            files: '1',
            sections: [
              { path: 'src/components/Button.tsx', add: 5, del: 2, lines: [] },
            ],
          },
        },
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText(/Code Diff:/i)).toBeInTheDocument();
    });

    it('should display test artifact if present', () => {
      // SPEC: Modal should show test results if test artifact exists
      const ticket = createMockTicket({
        artifacts: {
          tests: {
            summary: '5 passed',
            cmd: 'npm test',
            rows: [],
          },
        },
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText(/Test Results:/i)).toBeInTheDocument();
    });

    it('should display logs if present', () => {
      // SPEC: Modal should show execution logs if available
      const ticket = createMockTicket({
        artifacts: {
          logs: [
            { time: '00:00', tag: 'info', text: 'Starting agent run...' },
            { time: '00:01', tag: 'info', text: 'Process completed' },
          ],
        },
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      // Logs should be displayed in some form
      expect(screen.getByText(/logs|output|console/i)).toBeInTheDocument();
    });

    it('should display error artifact if present', () => {
      // SPEC: Modal should show error information if stage failed
      const ticket = createMockTicket({
        artifacts: {
          error: {
            message: 'Stage failed: timeout exceeded',
            run_code: 'timeout',
            stage_key: 'implementation',
            agent_id: 'backend_implementer',
            command: 'pytest',
          },
        },
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByText(/Stage failed: timeout exceeded/i)).toBeInTheDocument();
    });
  });

  describe('Edge Cases and Error States', () => {
    it('should handle missing acceptance criteria gracefully', () => {
      // SPEC: Should not crash if acceptance criteria is empty
      const ticket = createMockTicket({ acceptance_criteria: [] });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });

    it('should handle very long descriptions', () => {
      // SPEC: Should handle long text without breaking layout
      const longDescription = 'A'.repeat(5000);
      const ticket = createMockTicket({ description: longDescription });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      const dialog = screen.getByRole('dialog');
      expect(dialog).toBeInTheDocument();
      expect(dialog.textContent).toContain('A');
    });

    it('should handle empty acceptance criteria array', () => {
      // SPEC: Should not display acceptance criteria section if empty
      const ticket = createMockTicket({ acceptance_criteria: [] });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });

    it('should display loading state while fetching ticket details', () => {
      // SPEC: Should show loading indicator while data is loading
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} isLoading={true} />
      );

      expect(screen.getByText(/loading|fetching/i)).toBeInTheDocument();
    });

    it('should display error state when fetch fails', () => {
      // SPEC: Should show error message if ticket details fail to load
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal
          ticket={ticket}
          isOpen={true}
          onClose={() => {}}
          error="Failed to load ticket details"
        />
      );

      expect(screen.getByText('Failed to load ticket details')).toBeInTheDocument();
    });

    it('should handle null artifact data', () => {
      // SPEC: Should not crash when artifacts are null
      const ticket = createMockTicket({
        artifacts: {
          diff: null,
          logs: undefined,
          tests: null,
          error: null,
          context: undefined,
          live: null,
        },
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });
  });

  describe('Accessibility', () => {
    it('should have proper ARIA labels for all interactive elements', () => {
      // SPEC: Modal should be accessible to screen reader users
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      const dialog = screen.getByRole('dialog');
      expect(dialog).toHaveAttribute('aria-labelledby');
      expect(dialog).toHaveAttribute('aria-describedby');
    });

    it('should manage focus correctly when modal opens', () => {
      // SPEC: Focus should move to modal when it opens
      const ticket = createMockTicket();
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      const dialog = screen.getByRole('dialog');
      const focusIsOnDialog = document.activeElement === dialog || dialog.contains(document.activeElement as Node);
      expect(focusIsOnDialog).toBe(true);
    });
  });

  describe('Content Scrolling', () => {
    it('should display scrollbar for large acceptance criteria lists', () => {
      // SPEC: Modal should properly handle scrollable sections
      const ticket = createMockTicket({
        acceptance_criteria: Array.from({ length: 50 }, (_, i) => `Criterion ${i + 1}: A detailed requirement`),
      });
      renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={() => {}} />
      );

      // All criteria should be present (or accessible by scrolling the list)
      expect(screen.getAllByRole('checkbox')).toHaveLength(50);
      expect(screen.getByText('Criterion 50: A detailed requirement')).toBeInTheDocument();
    });
  });

  describe('Rapid Open/Close Cycles', () => {
    it('should handle rapid open/close without errors', async () => {
      // SPEC: Modal should be stable under rapid state changes
      const onClose = jest.fn();
      const ticket = createMockTicket();
      const { rerender } = renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={false} onClose={onClose} />
      );

      // Rapidly toggle open/close
      for (let i = 0; i < 5; i++) {
        rerender(
          <QueryClientProvider client={queryClient}>
            <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
          </QueryClientProvider>
        );

        if (i % 2 === 0) {
          rerender(
            <QueryClientProvider client={queryClient}>
              <TicketDetailsModal ticket={ticket} isOpen={false} onClose={onClose} />
            </QueryClientProvider>
          );
        }
      }

      // Should end in a valid state
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('should maintain data consistency across multiple open/close cycles', () => {
      // SPEC: Modal data should not corrupt with repeated opens
      const ticket = createMockTicket({
        title: 'Immutable Title',
        external_id: '16-modal-with-ticket-details',
      });
      const onClose = jest.fn();
      const { rerender } = renderWithQueryClient(
        <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
      );

      // First open
      expect(screen.getByRole('heading', { name: 'Immutable Title' })).toBeInTheDocument();

      // Close and reopen
      rerender(
        <QueryClientProvider client={queryClient}>
          <TicketDetailsModal ticket={ticket} isOpen={false} onClose={onClose} />
        </QueryClientProvider>
      );

      rerender(
        <QueryClientProvider client={queryClient}>
          <TicketDetailsModal ticket={ticket} isOpen={true} onClose={onClose} />
        </QueryClientProvider>
      );

      // Data should still be correct
      expect(screen.getByRole('heading', { name: 'Immutable Title' })).toBeInTheDocument();
      expect(screen.getByText('16-modal-with-ticket-details')).toBeInTheDocument();
    });
  });

  describe('Switching Between Tickets', () => {
    it('should update content when ticket prop changes while modal is open', () => {
      // SPEC: Modal should reflect new ticket data when ticket prop changes
      const ticket1 = createMockTicket({ id: 'ticket-1', title: 'First Ticket' });
      const ticket2 = createMockTicket({ id: 'ticket-2', title: 'Second Ticket' });
      const { rerender } = renderWithQueryClient(
        <TicketDetailsModal ticket={ticket1} isOpen={true} onClose={() => {}} />
      );

      expect(screen.getByRole('heading', { name: 'First Ticket' })).toBeInTheDocument();

      // Switch to different ticket
      rerender(
        <QueryClientProvider client={queryClient}>
          <TicketDetailsModal ticket={ticket2} isOpen={true} onClose={() => {}} />
        </QueryClientProvider>
      );

      expect(screen.getByRole('heading', { name: 'Second Ticket' })).toBeInTheDocument();
      expect(screen.queryByRole('heading', { name: 'First Ticket' })).not.toBeInTheDocument();
    });
  });
});

// Helper function to create mock ticket
function createMockTicket(overrides?: Partial<apiClient.TicketDetail>): apiClient.TicketDetail {
  return {
    id: 'ticket-123',
    external_id: '16-modal-with-ticket-details',
    title: 'Test Ticket',
    description: 'Test description',
    acceptance_criteria: [],
    checked_acceptance_criteria: [],
    state: 'in_progress',
    priority: 1,
    workspace_slug: 'loregarden',
    workflow_stage_key: 'test_design',
    workflow_stage_status: 'running',
    workflow_stage_name: 'Test Design',
    run_code: 'run_abc123',
    work_item_type: 'feature',
    parent_ticket_id: null,
    milestone: '',
    branch: '',
    child_count: 0,
    revision: 1,
    last_updated_by: 'test@example.com',
    current_stage_agent: 'implementation_agent',
    next_status: 'ready',
    blocking_issues: '',
    state_locked: false,
    workflow_template_slug: '',
    workflow_template_name: '',
    stages: [],
    artifacts: {
      diff: null,
      logs: [],
      tests: null,
      context: [],
      error: null,
      live: null,
    },
    ...overrides,
  };
}

/**
 * lg-work-model-2935 AC11 — the dialog's two failure states.
 *
 * This is the dialog a hold's "Add criteria" opens, so its failures are the
 * hold flow's failures. Both go through the dialog's own slots rather than a
 * toast or a `console.error`: the operator is inside a modal, and a message in
 * the corner behind it is a failure nobody sees.
 *
 *  - a failed SAVE keeps edit mode and the draft, renders `saveError` inline
 *    and leaves "Save changes" to retry;
 *  - a failed LOAD renders the error in the body in `var(--red)` with the close
 *    control live, because there is nothing else to do with the dialog.
 */
describe('AC11 — error states of the dialog a hold opens', () => {
  const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });

  it('renders a load failure in the body in var(--red), with the close control live', () => {
    render(
      <QueryClientProvider client={client()}>
        <TicketDetailsModal
          ticket={null}
          isOpen
          onClose={() => {}}
          error="The ticket could not be read (503)."
        />
      </QueryClientProvider>,
    );

    const message = screen.getByText('The ticket could not be read (503).');
    expect(message).toHaveStyle({ color: 'var(--red)' });
    expect(screen.getByRole('button', { name: 'Close ticket details' })).toBeEnabled();
    // Nothing to edit: no Edit, and no criteria editor behind the failure.
    expect(screen.queryByRole('button', { name: /^edit$/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /add criterion/i })).toBeNull();
  });

  it('closes on Escape while the load failure is on screen', () => {
    const onClose = jest.fn();
    render(
      <QueryClientProvider client={client()}>
        <TicketDetailsModal ticket={null} isOpen onClose={onClose} error="Read failed." />
      </QueryClientProvider>,
    );

    fireEvent.keyDown(document, { key: 'Escape' });

    expect(onClose).toHaveBeenCalled();
  });

  it('keeps edit mode, the draft and a live Save changes when a save fails', async () => {
    // MUTANT KILLED: leaving edit mode on failure, or disabling Save after one,
    // turns a transient 503 into lost text — and the operator has no second
    // copy of a criterion they just typed.
    const ticket = createMockTicket({ id: 'ticket-9', acceptance_criteria: [] });
    const onSave = jest.fn().mockRejectedValue(new Error('the server refused'));
    const node = (saveError?: string) => (
      <QueryClientProvider client={client()}>
        <TicketDetailsModal
          ticket={ticket}
          isOpen
          onClose={() => {}}
          onSave={onSave}
          saveError={saveError}
        />
      </QueryClientProvider>
    );
    const view = render(node());

    fireEvent.click(screen.getByRole('button', { name: /^edit$/i }));
    fireEvent.click(screen.getByRole('button', { name: /add criterion/i }));
    const typed = 'The importer refuses a deck with no cards.';
    fireEvent.change(screen.getByLabelText('Criterion 1'), { target: { value: typed } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());

    view.rerender(node('Saving failed: the server refused'));

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('the server refused');
    expect(alert).toHaveStyle({ color: 'var(--red)' });
    expect(screen.getByLabelText('Criterion 1')).toHaveValue(typed);
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeEnabled();
  });

  it('leaves the draft alone when Escape backs out of a failed save', async () => {
    // AC11: "Escape and Cancel still leave without losing text". Leaving edit
    // mode is the operator's decision; the text going with it is not, which is
    // what the draft being re-seeded from the ticket on re-entry would do.
    const ticket = createMockTicket({ id: 'ticket-9', acceptance_criteria: [] });
    render(
      <QueryClientProvider client={client()}>
        <TicketDetailsModal
          ticket={ticket}
          isOpen
          onClose={() => {}}
          onSave={jest.fn()}
          saveError="Saving failed: the server refused"
        />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole('button', { name: /^edit$/i }));
    fireEvent.keyDown(document, { key: 'Escape' });

    // One level: out of the editor, still in the dialog with the failure shown.
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull();
  });

  it('reports a save failure in the dialog, never through a bare console.error', async () => {
    // The gate (`ts_no_silent_failures_check.cjs`) cannot see a failure that is
    // logged AND rendered, so this asserts the console stays clean while the
    // operator-visible slot fills.
    const spy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const ticket = createMockTicket({ id: 'ticket-9' });
      const onSave = jest.fn().mockRejectedValue(new Error('the server refused'));
      render(
        <QueryClientProvider client={client()}>
          <TicketDetailsModal
            ticket={ticket}
            isOpen
            onClose={() => {}}
            onSave={onSave}
            saveError="Saving failed: the server refused"
          />
        </QueryClientProvider>,
      );

      fireEvent.click(screen.getByRole('button', { name: /^edit$/i }));
      fireEvent.change(screen.getByLabelText('Ticket title'), { target: { value: 'Retitled' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
      await waitFor(() => expect(onSave).toHaveBeenCalled());

      expect(screen.getByRole('alert')).toHaveTextContent('the server refused');
      expect(spy).not.toHaveBeenCalled();
    } finally {
      spy.mockRestore();
    }
  });
});
