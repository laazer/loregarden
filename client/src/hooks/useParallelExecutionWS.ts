/**
 * Parallel execution status, pushed rather than polled.
 *
 * Same shape as `useParallelExecution`, so the components that render the
 * queue did not have to change. The difference is where the data comes from:
 * a websocket while one is up, the polling hook while it is not — and the
 * caller is told honestly which, because the dashboard badge says so.
 *
 * The previous version dialled a Socket.IO server that was never mounted, so
 * it sat in 'connecting' indefinitely, needed a 30-second timer and a
 * once-a-second state poll to notice, and reported "Polling" forever. There is
 * no timeout here: the socket says when it is open and when it is not, and
 * both are acted on immediately.
 */

import { replaceEqualDeep } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';

import { API_BASE } from '../api/client';
import {
  DEFAULT_PARALLEL_STATS,
  QueueSocket,
  queueSocketUrl,
} from '../lib/queueSocket';
import type {
  ActiveRun,
  ParallelStats,
  CapacityWaiter,
  QueueLane,
  QueuedRun,
  QueueEvent,
  QueueSocketStatus,
  QueueStatusSnapshot,
} from '../lib/queueSocket';
import { useParallelExecution } from './useParallelExecution';

export type { ActiveRun, ParallelStats, QueuedRun, QueueEvent };

export interface ParallelExecutionWSStatus {
  activeRuns: ActiveRun[];
  queuedRuns: QueuedRun[];
  lanes: QueueLane[];
  /** Runs queued for a capacity lease that hold no lane; empty is the usual state. */
  waitingForCapacity: CapacityWaiter[];
  stats: ParallelStats;
  /** Projected seconds to clear, or null when the server has no history. */
  estimatedClearSeconds: number | null;
  /** Projected seconds until the last queued entry starts, on the same terms. */
  estimatedWaitSeconds: number | null;
  loading: boolean;
  error: string | null;
  /** What the failed read threw, for a surface that says why. */
  failure: unknown;
  /** Read the fallback again now; never rejects. */
  reload: () => Promise<void>;
  connectionState: QueueSocketStatus;
  isWebSocket: boolean;
}

/** How often the fallback polls while the socket is down. */
export const FALLBACK_POLL_INTERVAL = 5000;

export function useParallelExecutionWS(
  enabled: boolean = true,
  /**
   * Notified for each forwarded queue event. Held in a ref so a caller passing
   * an inline closure does not tear the socket down on every render.
   */
  onEvent?: (event: QueueEvent) => void
): ParallelExecutionWSStatus {
  const [snapshot, setSnapshot] = useState<QueueStatusSnapshot | null>(null);
  const [status, setStatus] = useState<QueueSocketStatus>('connecting');

  const eventHandler = useRef(onEvent);
  eventHandler.current = onEvent;

  const live = enabled && status === 'open';

  // Polls only while the socket is not carrying the data, and only while this
  // hook is wanted at all. `!live` alone is not enough: a disabled hook is also
  // not live, so a caller that switched off — the provider, once you navigate
  // off the queue page — would keep polling on every other page in the app.
  const fallback = useParallelExecution(FALLBACK_POLL_INTERVAL, enabled && !live);

  useEffect(() => {
    if (!enabled) {
      setStatus('closed');
      return;
    }

    setStatus('connecting');
    const socket = new QueueSocket(queueSocketUrl(API_BASE), {
      // The server pushes a snapshot every five seconds whether or not the
      // queue moved. Structural sharing keeps the previous object (and every
      // unchanged run inside it) when nothing did, so an idle queue does not
      // hand a new context value to every consumer — the sidebar included —
      // on each tick.
      onSnapshot: (next) => setSnapshot((prev) => replaceEqualDeep(prev, next)),
      onStatus: setStatus,
      onEvent: (event) => eventHandler.current?.(event),
    });
    socket.open();

    return () => {
      socket.close();
      // Drop the snapshot with the socket it came from, so a reconnect does
      // not render a stale queue until its first push lands.
      setSnapshot(null);
    };
  }, [enabled]);

  return useMemo(() => {
    if (live && snapshot) {
      return {
        activeRuns: snapshot.active_runs,
        queuedRuns: snapshot.queued_runs,
        lanes: snapshot.lanes ?? [],
        waitingForCapacity: snapshot.waiting_for_capacity ?? [],
        stats: snapshot.stats ?? DEFAULT_PARALLEL_STATS,
        estimatedClearSeconds: snapshot.estimated_clear_seconds ?? null,
        estimatedWaitSeconds: snapshot.estimated_wait_seconds ?? null,
        loading: false,
        error: null,
        failure: null,
        reload: fallback.reload,
        connectionState: status,
        isWebSocket: true,
      };
    }

    return {
      activeRuns: fallback.activeRuns,
      queuedRuns: fallback.queuedRuns,
      lanes: fallback.lanes,
      waitingForCapacity: fallback.waitingForCapacity,
      stats: fallback.stats,
      estimatedClearSeconds: fallback.estimatedClearSeconds,
      estimatedWaitSeconds: fallback.estimatedWaitSeconds,
      // Connected but still waiting on the first frame is loading too, or the
      // dashboard would flash an empty queue before its first snapshot.
      loading: live ? true : fallback.loading,
      error: fallback.error,
      failure: fallback.failure,
      reload: fallback.reload,
      connectionState: status,
      isWebSocket: false,
    };
  }, [live, snapshot, status, fallback]);
}
