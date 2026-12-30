/**
 * Advanced queue control panel for solo developers
 * Pause/resume runs, cancel queued runs, manual slot management
 */

import { useState } from 'react';
import { api } from '../api/client';
import { useAgentAction } from '../lib/agentActions/useAgentAction';
import { queuedEntryId } from '../lib/queueSocket';
import { describeError } from '../state/toastStore';
import type { ActiveRun, QueuedRun } from '../hooks/useParallelExecution';
import { Button } from './ui/Button';
import { Input } from './ui/Input';
import { NothingYet } from "./garden/GardenState";
import './QueueAdvancedControls.css';

export type { ActiveRun, QueuedRun };

export interface QueueAdvancedControlsProps {
  activeRuns: ActiveRun[];
  queuedRuns: QueuedRun[];
  onRunControl?: (action: string, runId: string) => Promise<void>;
}

export function QueueAdvancedControls({
  activeRuns = [],
  queuedRuns = [],
  onRunControl,
}: QueueAdvancedControlsProps) {
  const [expandedRun, setExpandedRun] = useState<string | null>(null);
  const [checkedRuns, setCheckedRuns] = useState<Set<string>>(new Set());
  const [isProcessing, setIsProcessing] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // A run leaves the queue while its box is ticked (it starts, or someone else
  // cancels it); only what is still queued is selected.
  const selectedRuns = new Set(
    queuedRuns.map(queuedEntryId).filter((runId) => checkedRuns.has(runId))
  );

  // The same call the row's Promote / Cancel buttons make — not through
  // handleRunAction, which keeps a failure in local state and would tell the
  // agent it worked.
  const agentQueueAction = async (action: 'promote' | 'cancel', runId: string) => {
    if (!queuedRuns.some((run) => queuedEntryId(run) === runId)) {
      throw new Error(`run ${runId} is not in the queue`);
    }
    await (onRunControl ? onRunControl(action, runId) : api.queueRunAction(runId, action));
    return { run_id: runId, [action === 'promote' ? 'promoted' : 'cancelled']: true };
  };
  useAgentAction('queue.promote', async ({ run_id }) => agentQueueAction('promote', run_id));
  useAgentAction('queue.cancel', async ({ run_id }) => agentQueueAction('cancel', run_id));

  const handleRunAction = async (action: string, runId: string) => {
    setIsProcessing(runId);
    setError(null);

    try {
      if (onRunControl) {
        await onRunControl(action, runId);
      } else {
        await api.queueRunAction(runId, action);
      }

      setExpandedRun(null);
    } catch (err) {
      setError(describeError(err, `Failed to ${action} run`));
    } finally {
      setIsProcessing(null);
    }
  };

  const handleBulkAction = async (action: string) => {
    if (selectedRuns.size === 0) return;

    setIsProcessing('bulk');
    setError(null);

    try {
      // fetch resolves for 4xx/5xx, so a rejected promise is only the network
      // half of the story: a run the server refused has to be counted too, or
      // a bulk action every one of whose calls failed reports nothing wrong.
      const results = await Promise.allSettled(
        Array.from(selectedRuns).map((runId) => api.queueRunAction(runId, action))
      );

      const rejections = results.filter((r) => r.status === 'rejected');
      if (rejections.length > 0) {
        const [first] = rejections;
        const detail = describeError(first.reason, `Failed to ${action}`);
        setError(
          rejections.length === 1
            ? detail
            : `Failed to ${action} ${rejections.length} of ${results.length} run(s): ${detail}`
        );
      }

      setCheckedRuns(new Set());
    } catch (err) {
      setError(describeError(err, `Failed to ${action} runs`));
    } finally {
      setIsProcessing(null);
    }
  };

  const toggleRunSelection = (runId: string) => {
    const newSelected = new Set(selectedRuns);
    if (newSelected.has(runId)) {
      newSelected.delete(runId);
    } else {
      newSelected.add(runId);
    }
    setCheckedRuns(newSelected);
  };

  return (
    <div className="queue-advanced-controls">
      <div className="controls-header">
        <h3>Queue Controls</h3>
        {selectedRuns.size > 0 && (
          <span className="selection-badge">{selectedRuns.size} selected</span>
        )}
      </div>

      {error && (
        <div className="controls-error">
          <span>{error}</span>
          <button
            className="error-dismiss"
            onClick={() => setError(null)}
            aria-label="Dismiss error"
          >
            ✕
          </button>
        </div>
      )}

      {/* Active Runs — read-only. Stopping or suspending an in-flight agent
          needs process control the runtime doesn't have yet, so there are no
          actions to offer here. */}
      {activeRuns.length > 0 && (
        <div className="controls-section">
          <div className="section-title">Active Runs</div>
          <div className="runs-list">
            {activeRuns.map((run) => (
              <div key={run.run_id} className="run-control-item active">
                <div className="run-info">
                  <div className="run-ticket bud">{run.ticket_title || run.ticket_id}</div>
                  <div className="run-detail">
                    Slot {run.slot_number} • {run.elapsed_seconds}s elapsed
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Queued Runs Controls */}
      {queuedRuns.length > 0 && (
        <div className="controls-section">
          <div className="section-title">Queued Runs</div>
          <div className="runs-list">
            {queuedRuns.map((run) => (
              <div
                key={queuedEntryId(run)}
                className={`run-control-item queued ${
                  selectedRuns.has(queuedEntryId(run)) ? 'selected' : ''
                }`}
              >
                <Input
                  type="checkbox"
                  checked={selectedRuns.has(queuedEntryId(run))}
                  onChange={() => toggleRunSelection(queuedEntryId(run))}
                  aria-label={`Select ${run.ticket_title || run.ticket_id}`}
                />

                <div className="run-info">
                  <div className="run-ticket bud">{run.ticket_title || run.ticket_id}</div>
                  <div className="run-detail">
                    #{run.position} • Waiting {Math.round(run.wait_seconds / 60)}m
                  </div>
                </div>

                <Button
                  variant="plain"
                  className="run-control-toggle"
                  onClick={() =>
                    setExpandedRun(
                      expandedRun === queuedEntryId(run) ? null : queuedEntryId(run)
                    )
                  }
                  aria-expanded={expandedRun === queuedEntryId(run)}
                  aria-label="Toggle controls"
                >
                  ⋯
                </Button>

                {expandedRun === queuedEntryId(run) && (
                  <div className="run-actions">
                    <Button
                      variant="plain"
                      className="action-btn promote"
                      onClick={() =>
                        handleRunAction('promote', queuedEntryId(run))
                      }
                      disabled={isProcessing === queuedEntryId(run)}
                    >
                      {isProcessing === queuedEntryId(run) ? '⏳' : '⬆'} Promote
                    </Button>
                    <Button
                      variant="plain"
                      className="action-btn cancel"
                      onClick={() =>
                        handleRunAction('cancel', queuedEntryId(run))
                      }
                      disabled={isProcessing === queuedEntryId(run)}
                    >
                      {isProcessing === queuedEntryId(run) ? '⏳' : '✕'} Cancel
                    </Button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Bulk Actions */}
      {selectedRuns.size > 0 && (
        <div className="bulk-actions">
          <Button
            variant="plain"
            className="bulk-btn cancel"
            onClick={() => handleBulkAction('cancel')}
            disabled={isProcessing === 'bulk'}
          >
            {isProcessing === 'bulk' ? '⏳' : '✕'} Cancel Selected ({selectedRuns.size})
          </Button>
          <Button
            variant="plain"
            className="bulk-btn"
            onClick={() => setCheckedRuns(new Set())}
            disabled={isProcessing === 'bulk'}
          >
            Clear Selection
          </Button>
        </div>
      )}

      {/* Empty State */}
      {activeRuns.length === 0 && queuedRuns.length === 0 && (
        <NothingYet line title="No active or queued runs" action={null} />
      )}
    </div>
  );
}
