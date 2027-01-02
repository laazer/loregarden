/**
 * What the queue dashboard actually gets from `useParallelExecutionWS`, and
 * whether the "Real-time" badge it drives is telling the truth.
 *
 * The socket is faked at the `WebSocket` global rather than by mocking the
 * hook's own module, so the connection lifecycle under test is the real one —
 * including starting in CONNECTING, which is where the client this replaced
 * spent its entire life.
 */

import { act, renderHook, waitFor } from '@testing-library/react';

import { FALLBACK_POLL_INTERVAL, useParallelExecutionWS } from '../useParallelExecutionWS';
import type { QueueStatusSnapshot } from '../../lib/queueSocket';

const SNAPSHOT: QueueStatusSnapshot = {
  active_runs: [
    {
      run_id: 'run-1',
      ticket_id: 'ticket-1',
      slot_number: 1,
      elapsed_seconds: 12,
      status: 'running',
      agent_id: 'dev',
      assigned_at: null,
      last_seen_at: null,
      // Not in a capacity line, which is the usual state (lg-carry-product-3560).
      capacity_wait: null,
    },
  ],
  queued_runs: [],
  lanes: [],
  waiting_for_capacity: [],
  available_slots: 2,
  total_slots: 3,
  queue_length: 0,
  stats: {
    max_concurrent: 3,
    active_count: 1,
    available_slots: 2,
    queued_count: 0,
    total_slots_occupied: 1,
    longest_wait_seconds: 0,
  },
};

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;

  readyState = FakeWebSocket.CONNECTING;
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  readonly url: string;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  finishHandshake(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  push(snapshot: QueueStatusSnapshot): void {
    this.onmessage?.({
      data: JSON.stringify({ type: 'queue_status', data: snapshot }),
    } as MessageEvent);
  }

  drop(): void {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.();
  }

  close(): void {
    this.readyState = FakeWebSocket.CLOSED;
  }
}

const originalWebSocket = global.WebSocket;

beforeEach(() => {
  FakeWebSocket.instances = [];
  (global as unknown as { WebSocket: unknown }).WebSocket = FakeWebSocket;
  // Never resolves. These tests care about *whether* the fallback polls, not
  // what it returns, and a resolving fetch would settle after the assertions
  // and update state outside act() — noise that hides real warnings.
  global.fetch = jest.fn(() => new Promise(() => {})) as unknown as typeof fetch;
});

afterEach(() => {
  jest.useRealTimers();
  (global as unknown as { WebSocket: unknown }).WebSocket = originalWebSocket;
  jest.restoreAllMocks();
});

const latest = () => FakeWebSocket.instances[FakeWebSocket.instances.length - 1];

/**
 * Let one whole fallback poll interval pass, on a faked clock.
 *
 * A real wait here was 50ms against a 5s interval: it could only catch a
 * fetch made at once, never a poll left running. The test that calls this
 * fakes timers before it renders, so the hook's `setInterval` is on the faked
 * clock and fires here if it was left running.
 */
async function pastOnePollInterval(): Promise<void> {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(FALLBACK_POLL_INTERVAL + 1);
  });
}

it('opens the shared queue socket', () => {
  renderHook(() => useParallelExecutionWS());

  expect(FakeWebSocket.instances).toHaveLength(1);
  expect(latest().url).toContain('/ws/queue');
});

it('does not claim real-time before the handshake completes', () => {
  const { result } = renderHook(() => useParallelExecutionWS());

  expect(result.current.isWebSocket).toBe(false);
  expect(result.current.connectionState).toBe('connecting');
});

it('does not claim real-time while connected but before the first snapshot', () => {
  const { result } = renderHook(() => useParallelExecutionWS());

  act(() => latest().finishHandshake());

  // Connected is not the same as having data; the badge must not promise a
  // live view of a queue it has not received yet.
  expect(result.current.isWebSocket).toBe(false);
});

it('reports real-time and the pushed data once a snapshot arrives', () => {
  const { result } = renderHook(() => useParallelExecutionWS());

  act(() => {
    latest().finishHandshake();
    latest().push(SNAPSHOT);
  });

  expect(result.current.isWebSocket).toBe(true);
  expect(result.current.connectionState).toBe('open');
  expect(result.current.activeRuns).toEqual(SNAPSHOT.active_runs);
  expect(result.current.stats).toEqual(SNAPSHOT.stats);
  expect(result.current.loading).toBe(false);
});

it('stops polling once the socket is carrying the data', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  renderHook(() => useParallelExecutionWS());
  await waitFor(() => expect(global.fetch).toHaveBeenCalled());

  const pollsBefore = (global.fetch as jest.Mock).mock.calls.length;
  act(() => {
    latest().finishHandshake();
    latest().push(SNAPSHOT);
  });

  // The poll interval is torn down with the effect, so no further requests —
  // not even once a whole interval has passed on the faked clock.
  await pastOnePollInterval();
  expect((global.fetch as jest.Mock).mock.calls.length).toBe(pollsBefore);
});

it('falls back to polling the moment the connection drops', async () => {
  const { result } = renderHook(() => useParallelExecutionWS());
  act(() => {
    latest().finishHandshake();
    latest().push(SNAPSHOT);
  });
  expect(result.current.isWebSocket).toBe(true);

  act(() => latest().drop());

  // No 30-second timeout: the drop itself is the signal.
  expect(result.current.isWebSocket).toBe(false);
  expect(result.current.connectionState).toBe('closed');
  await waitFor(() => expect(global.fetch).toHaveBeenCalled());
});

it('opens no socket when disabled', () => {
  const { result } = renderHook(() => useParallelExecutionWS(false));

  expect(FakeWebSocket.instances).toHaveLength(0);
  expect(result.current.isWebSocket).toBe(false);
});

it('does not poll when disabled, even with a workspace in hand', async () => {
  // The fallback runs while the socket is not live, and a disabled hook is not
  // live either — so gating it on `!live` alone made a caller that switched off
  // poll forever. The provider does exactly that when you leave the queue page,
  // with the workspace still resolved from cache, so this polled the queue on
  // every other page in the app.
  jest.useFakeTimers({ advanceTimers: true });
  renderHook(() => useParallelExecutionWS(false));

  await pastOnePollInterval();
  expect(global.fetch).not.toHaveBeenCalled();
});

it('resumes polling when re-enabled without a socket', async () => {
  const { rerender } = renderHook(
    ({ on }) => useParallelExecutionWS(on),
    { initialProps: { on: false } },
  );
  expect(global.fetch).not.toHaveBeenCalled();

  rerender({ on: true });

  await waitFor(() => expect(global.fetch).toHaveBeenCalled());
});

it('opens no socket while disabled', () => {
  renderHook(() => useParallelExecutionWS(false));

  expect(FakeWebSocket.instances).toHaveLength(0);
});

it('drops its snapshot when the socket goes away', () => {
  const { result, rerender } = renderHook(
    ({ on }) => useParallelExecutionWS(on),
    { initialProps: { on: true } },
  );
  act(() => {
    latest().finishHandshake();
    latest().push(SNAPSHOT);
  });
  expect(result.current.activeRuns).toEqual(SNAPSHOT.active_runs);

  rerender({ on: false });

  // A snapshot outlives the socket it came from only as a stale answer, which
  // is worse than a slow one.
  expect(result.current.activeRuns).toEqual([]);
  expect(result.current.isWebSocket).toBe(false);
});

it('closes the socket on unmount', () => {
  const { unmount } = renderHook(() => useParallelExecutionWS());
  act(() => latest().finishHandshake());

  const socket = latest();
  unmount();

  expect(socket.readyState).toBe(FakeWebSocket.CLOSED);
});

it('keeps the same value when an idle tick pushes an identical snapshot', () => {
  const { result } = renderHook(() => useParallelExecutionWS());
  act(() => {
    latest().finishHandshake();
    latest().push(SNAPSHOT);
  });
  const before = result.current;

  act(() => latest().push(JSON.parse(JSON.stringify(SNAPSHOT)) as QueueStatusSnapshot));

  // A new value here re-renders every consumer of the app-wide queue context,
  // the sidebar included, every five seconds the queue sits idle.
  expect(result.current).toBe(before);
});

it('takes a changed snapshot and keeps the parts that did not change', () => {
  const { result } = renderHook(() => useParallelExecutionWS());
  act(() => {
    latest().finishHandshake();
    latest().push(SNAPSHOT);
  });
  const before = result.current;
  const ticked = JSON.parse(JSON.stringify(SNAPSHOT)) as QueueStatusSnapshot;
  ticked.active_runs[0].elapsed_seconds = 17;

  act(() => latest().push(ticked));

  expect(result.current).not.toBe(before);
  expect(result.current.activeRuns[0].elapsed_seconds).toBe(17);
  expect(result.current.stats).toBe(before.stats);
});
