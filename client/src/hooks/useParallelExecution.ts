/**
 * React hook for parallel execution status and management.
 * Polls API for active/queued runs and queue statistics.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { request } from '../api/http';
import { describeError } from '../state/toastStore';
import { DEFAULT_PARALLEL_STATS } from '../lib/queueSocket';
import type {
  ActiveRun,
  CapacityWaiter,
  ParallelStats,
  QueueLane,
  QueuedRun,
  QueueStatusSnapshot,
} from '../lib/queueSocket';

// The shapes moved down to lib/queueSocket, where the socket that carries them
// lives; re-exported so components keep importing them from the hook they use.
export type { ActiveRun, ParallelStats, QueuedRun };

export interface ParallelExecutionStatus {
  activeRuns: ActiveRun[];
  queuedRuns: QueuedRun[];
  lanes: QueueLane[];
  /** Runs queued for a capacity lease that hold no lane; empty is the usual state. */
  waitingForCapacity: CapacityWaiter[];
  stats: ParallelStats;
  estimatedClearSeconds: number | null;
  estimatedWaitSeconds: number | null;
  loading: boolean;
  error: string | null;
  /** What the failed read threw, for a surface that says why. */
  failure: unknown;
  /** Read again now; a failure lands in `failure`, never as a rejection. */
  reload: () => Promise<void>;
}

const DEFAULT_POLL_INTERVAL = 5000; // 5 seconds

export function useParallelExecution(
  pollInterval: number = DEFAULT_POLL_INTERVAL,
  /**
   * Off while the queue socket is carrying this data. React forbids calling a
   * hook conditionally, so the only way for `useParallelExecutionWS` to stop
   * polling once its socket is up is to say so here — otherwise every
   * dashboard would poll *and* hold a socket, which is worse than either.
   */
  enabled: boolean = true
): ParallelExecutionStatus {
  const [activeRuns, setActiveRuns] = useState<ActiveRun[]>([]);
  const [queuedRuns, setQueuedRuns] = useState<QueuedRun[]>([]);
  const [lanes, setLanes] = useState<QueueLane[]>([]);
  const [waitingForCapacity, setWaitingForCapacity] = useState<CapacityWaiter[]>([]);
  const [stats, setStats] = useState<ParallelStats>(DEFAULT_PARALLEL_STATS);
  const [estimatedClearSeconds, setEstimatedClearSeconds] = useState<number | null>(null);
  const [estimatedWaitSeconds, setEstimatedWaitSeconds] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState<unknown>(null);

  // Set only while this hook is mounted and wanted, so an answer that lands
  // after the socket took over cannot overwrite what the socket carries.
  const wanted = useRef(false);

  const reload = useCallback(async () => {
    try {
      const data = await request<Partial<QueueStatusSnapshot> & { available_slots?: number }>('/api/parallel/status');
      if (!wanted.current) return;
      setActiveRuns(data.active_runs || []);
      setQueuedRuns(data.queued_runs || []);
      setLanes(data.lanes || []);
      setWaitingForCapacity(data.waiting_for_capacity || []);
      setStats(data.stats || {
        max_concurrent: 3,
        active_count: data.active_runs?.length || 0,
        available_slots: data.available_slots || 3,
        queued_count: data.queued_runs?.length || 0,
        total_slots_occupied: data.active_runs?.length || 0,
        longest_wait_seconds: 0,
      });
      // Absent (older backend) and null (no run history) mean the same
      // thing to the dashboard: no estimate to show.
      setEstimatedClearSeconds(data.estimated_clear_seconds ?? null);
      setEstimatedWaitSeconds(data.estimated_wait_seconds ?? null);
      setFailure(null);
    } catch (err) {
      // Previous data is kept; the failure is what the consumers draw.
      if (wanted.current) setFailure(err);
    } finally {
      if (wanted.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!enabled) {
      setLoading(false);
      return;
    }

    wanted.current = true;
    void reload();
    const intervalId = setInterval(() => void reload(), pollInterval);

    return () => {
      wanted.current = false;
      clearInterval(intervalId);
    };
  }, [pollInterval, enabled, reload]);

  return {
    activeRuns,
    queuedRuns,
    lanes,
    waitingForCapacity,
    stats,
    estimatedClearSeconds,
    estimatedWaitSeconds,
    loading,
    error: failure === null ? null : describeError(failure, 'Failed to fetch status'),
    failure,
    reload,
  };
}
