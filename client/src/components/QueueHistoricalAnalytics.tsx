/**
 * Historical Analytics for queue performance
 *
 * Answers, for the operator: for each kind of work, how reliable and how slow
 * are its runs, and is that still true this week? The action is the 7d/30d/90d
 * selector above the cards; the cards themselves lead nowhere and so stay out
 * of the tab order.
 *
 * `work_item_type` is a closed set and the live database holds five values, so
 * the layout stays cards — well under the twelve-card ceiling, with no table,
 * grouping, filter or pagination.
 *
 * The rates arrive as `number | null`. `null` means not-applicable (no runs in
 * that window) and is never coerced: `Math.round(null * 100)` is `0` and
 * `null < 0.85` is `true`, so a coerced null grades a type "poor" and warns
 * about runs that never happened. Every read of a rate here branches on it
 * first.
 */

import { useState, useEffect } from 'react';
import { request } from '../api/http';
import { describeError } from '../state/toastStore';
import './QueueHistoricalAnalytics.css';
import { progressFillStyle } from '../lib/progressFill';
import { Button } from './ui/Button';
import { MutedDash } from './ui/MutedDash';

export interface RunMetrics {
  /** `null` when the tickets behind these runs carried no work type. */
  ticket_type: string | null;
  count: number;
  avg_duration_seconds: number;
  min_duration_seconds: number;
  max_duration_seconds: number;
  /** `null` when `count` is 0 — not-applicable, not zero percent. */
  success_rate: number | null;
  successes: number;
  failures: number;
  last_7_days_count: number;
  /** `null` when `last_7_days_count` is 0 — live `task` today. */
  last_7_days_success_rate: number | null;
  last_7_days_successes: number;
  last_7_days_failures: number;
}

export interface QueueAnalyticsProps {
  /** Optional: omit for the shared pool across every workspace. */
  workspaceId?: string;
}

/**
 * What the card is titled when the tickets behind it carried no work type.
 *
 * The server used to synthesise the string "unknown" into the same keyspace as
 * `bug` and `feature`, and it reached the operator as a card titled "unknown".
 * The null is keyed off a sentinel here instead, so the card still says what it
 * is without a synthesised value sitting among the real ones.
 */
const UNTYPED_LABEL = 'no work type';
const UNTYPED_KEY = '__untyped__';

/** Why a rate is missing, said in full for whoever cannot see the layout. */
const NO_WINDOW_RATE = 'success rate not applicable — no runs in this window';
const NO_RECENT_RATE = 'success rate not applicable — no runs in the last 7 days';
const NO_OVERALL_RATE =
  'overall success rate not applicable — no ticket type has a rate in this window';

export function QueueHistoricalAnalytics({
  workspaceId,
}: QueueAnalyticsProps) {
  const [metrics, setMetrics] = useState<RunMetrics[]>([]);
  const [timeRange, setTimeRange] = useState<'7d' | '30d' | '90d'>('7d');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    // An answer for a range the operator has since left must not replace the
    // one on screen.
    let current = true;
    setLoading(true);
    setError(null);

    const path = workspaceId
      ? `/api/parallel/workspace/${workspaceId}/analytics?range=${timeRange}`
      : `/api/parallel/analytics?range=${timeRange}`;
    request<{ metrics: RunMetrics[] }>(path)
      .then((data) => {
        if (current) setMetrics(data.metrics);
      })
      .catch((err: unknown) => {
        if (current) setError(describeError(err, 'Failed to load analytics'));
      })
      .finally(() => {
        if (current) setLoading(false);
      });

    return () => {
      current = false;
    };
  }, [workspaceId, timeRange, attempt]);

  // Each type's own rate and average, weighed by its runs: a type with one run
  // must not move the total as far as a type with six hundred.
  const totalRuns = metrics.reduce((sum, m) => sum + m.count, 0);

  // A type with no rate leaves the weighted mean entirely — the numerator AND
  // the denominator. Keeping its runs in the denominator alone would drag the
  // headline down for runs nobody measured, which on live data is the largest
  // weight in the set.
  const rated = metrics.filter((m) => m.success_rate !== null);
  const ratedRuns = rated.reduce((sum, m) => sum + m.count, 0);
  const overallRate =
    ratedRuns === 0
      ? null
      : rated.reduce((sum, m) => sum + (m.success_rate as number) * m.count, 0) / ratedRuns;
  const unrated = metrics.length - rated.length;

  const weightedDuration =
    totalRuns === 0
      ? 0
      : metrics.reduce((sum, m) => sum + m.avg_duration_seconds * m.count, 0) / totalRuns;

  const formatDuration = (seconds: number) => {
    if (seconds < 60) return `${Math.round(seconds)}s`;
    const minutes = Math.floor(seconds / 60);
    return `${minutes}m`;
  };

  /** Only ever called with a rate that exists; a null has no grade at all. */
  const getSuccessColor = (rate: number) => {
    if (rate >= 0.95) return 'excellent';
    if (rate >= 0.85) return 'good';
    if (rate >= 0.75) return 'fair';
    return 'poor';
  };

  return (
    <div className="queue-analytics-container">
      <div className="analytics-header">
        <h3>Run Performance History</h3>
        <div className="time-range-selector">
          {(['7d', '30d', '90d'] as const).map((range) => (
            <Button
              key={range}
              variant="plain"
              className={`range-btn ${timeRange === range ? 'active' : ''}`}
              aria-pressed={timeRange === range}
              onClick={() => setTimeRange(range)}
            >
              {range === '7d' && 'Last 7 days'}
              {range === '30d' && 'Last 30 days'}
              {range === '90d' && 'Last 90 days'}
            </Button>
          ))}
        </div>
      </div>

      {loading ? (
        // The card shape is known and a request fires on every range click, so
        // the wait is the shape of the answer rather than a line of prose. The
        // bars say nothing to a screen reader, so the region announces the wait
        // once, politely, the way `ui/PaneSkeleton` does.
        <div
          className="analytics-grid"
          role="status"
          aria-live="polite"
          aria-busy="true"
          aria-label="Loading analytics…"
        >
          {[0, 1, 2].map((row) => (
            <div
              key={row}
              className="analytics-skeleton-card"
              data-testid="analytics-card-skeleton"
              aria-hidden
            />
          ))}
        </div>
      ) : error ? (
        <div className="analytics-error" role="alert">
          <span>{error}</span>
          <Button variant="secondary" compact onClick={() => setAttempt((n) => n + 1)}>
            Retry
          </Button>
        </div>
      ) : metrics.length === 0 ? (
        // Zero cards means nothing ran. A card with a dash means this type ran
        // but not lately — the two states must not read alike.
        <div className="analytics-empty">
          <p>No run history available yet</p>
          <p className="empty-hint">
            Run some tickets to see performance trends
          </p>
        </div>
      ) : (
        <div className="analytics-grid">
          {metrics.map((metric) => {
            const windowRate = metric.success_rate;
            const grade = windowRate === null ? null : getSuccessColor(windowRate);
            const recentRate = metric.last_7_days_success_rate;

            return (
              <div key={metric.ticket_type ?? UNTYPED_KEY} className="analytics-card">
                <div className="card-header">
                  <div className="ticket-type">{metric.ticket_type ?? UNTYPED_LABEL}</div>
                  <div className={grade ? `success-badge ${grade}` : 'success-badge'}>
                    {windowRate === null ? (
                      <MutedDash reason={NO_WINDOW_RATE} />
                    ) : (
                      `${Math.round(windowRate * 100)}%`
                    )}
                  </div>
                </div>

                <div className="card-metrics">
                  <div className="metric-row">
                    <span className="metric-label">Total Runs</span>
                    <span className="metric-value">{metric.count}</span>
                  </div>

                  <div className="metric-row">
                    <span className="metric-label">Avg Duration</span>
                    <span className="metric-value">
                      {formatDuration(metric.avg_duration_seconds)}
                    </span>
                  </div>

                  <div className="metric-row">
                    <span className="metric-label">Range</span>
                    <span className="metric-value">
                      {formatDuration(metric.min_duration_seconds)} —{' '}
                      {formatDuration(metric.max_duration_seconds)}
                    </span>
                  </div>

                  {/* The run count stays beside the dash: the operator has to
                      learn that the window figure above is the one to read. */}
                  <div className="metric-row">
                    <span className="metric-label">Last 7 Days</span>
                    <span className="metric-value">
                      {metric.last_7_days_count} runs (
                      {recentRate === null ? (
                        <MutedDash reason={NO_RECENT_RATE} />
                      ) : (
                        `${Math.round(recentRate * 100)}%`
                      )}
                      )
                    </span>
                  </div>
                </div>

                {/* No bar for a rate that does not exist: a 0% fill, and an
                    empty track, both read as total failure. */}
                {windowRate !== null && grade && (
                  <div className="success-bar">
                    <div
                      className={`success-fill ${grade}`}
                      style={progressFillStyle(windowRate * 100)}
                    />
                  </div>
                )}

                {/* Every insight is a remark about a rate or about a duration
                    measured over the same runs, so a window with no rate gets
                    none of them rather than a remark about nothing. */}
                {windowRate !== null && (
                  <div className="card-insights">
                    {metric.avg_duration_seconds < 120 && (
                      <div className="insight fast">
                        ⚡ Fast execution
                      </div>
                    )}
                    {windowRate >= 0.95 && (
                      <div className="insight reliable">
                        ✓ Highly reliable
                      </div>
                    )}
                    {windowRate < 0.85 && (
                      <div className="insight concerning">
                        ⚠️ Success rate needs attention
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Summary Statistics */}
      {!loading && !error && metrics.length > 0 && (
        <div className="analytics-summary">
          <div className="summary-card">
            <div className="summary-label">Overall Success Rate</div>
            <div className="summary-value">
              {overallRate === null ? (
                <MutedDash reason={NO_OVERALL_RATE} />
              ) : (
                `${Math.round(overallRate * 100)}%`
              )}
            </div>
            {/* Said only when it happened: a permanent "0 of 5 types" line is
                a sentence about nothing on every render. */}
            {unrated > 0 && (
              <div className="summary-note">
                {unrated} of {metrics.length} types {unrated === 1 ? 'has' : 'have'} no rate
                this window
              </div>
            )}
          </div>

          <div className="summary-card">
            <div className="summary-label">Total Runs Completed</div>
            <div className="summary-value">
              {totalRuns}
            </div>
          </div>

          <div className="summary-card">
            <div className="summary-label">Average Run Duration</div>
            <div className="summary-value">
              {formatDuration(weightedDuration)}
            </div>
          </div>

          <div className="summary-card">
            <div className="summary-label">Ticket Types Tracked</div>
            <div className="summary-value">{metrics.length}</div>
          </div>
        </div>
      )}
    </div>
  );
}
