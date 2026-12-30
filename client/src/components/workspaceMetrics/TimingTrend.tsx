import { useState } from "react";

import type { DailyTiming } from "../../api/workspaceMetricsApi";
import { duration } from "../../lib/duration";
import { Button } from "../ui/Button";
import { NothingYet } from "../garden/GardenState";

interface TimingTrendProps {
  /** Names the chart and its table: "CI time per landing". */
  label: string;
  days: DailyTiming[];
  /** A horizontal line the bars are read against (the push budget), when there is one. */
  budgetSeconds?: number | null;
  /** Label for the count column: "Landings ended", "Pushes". */
  runsLabel: string;
  failedLabel: string;
  /** Show the median-tests column (pre-push records the count; the queue does not). */
  showTests?: boolean;
}

const WIDTH = 640;
const HEIGHT = 140;
const GAP = 2;
/** Days the table lists before "Show every day": two weeks, the two medians compared. */
const RECENT_DAYS = 14;
const DAY_MS = 86_400_000;

/** Whole UTC days from `first` to `day`; both are `YYYY-MM-DD`. */
function dayOffset(first: string, day: string): number {
  return Math.round((Date.parse(`${day}T00:00:00Z`) - Date.parse(`${first}T00:00:00Z`)) / DAY_MS);
}

/**
 * One bar per UTC day, its height the day's median, so a creeping suite reads
 * as a rising slope. The picture is `role="img"` with its range in words; the
 * same numbers are a real table one click away, newest first, for a screen
 * reader and for anyone reading values rather than shape.
 */
export function TimingTrend({ label, days, budgetSeconds, runsLabel, failedLabel, showTests }: TimingTrendProps) {
  const [showAll, setShowAll] = useState(false);
  if (days.length === 0) {
    return <NothingYet line title="No runs ended in this window" action={null} />;
  }
  const timed = days.filter((day): day is DailyTiming & { median_seconds: number } => day.median_seconds !== null);
  // The top of the scale, which may be the budget rather than any day.
  const scaleTop = Math.max(...timed.map((day) => day.median_seconds), budgetSeconds ?? 0, 1);
  // Bars sit on the calendar, not in a row: a day with no runs is a gap, so a
  // quiet week does not read as a steady one.
  const span = dayOffset(days[0].day, days[days.length - 1].day) + 1;
  const slot = WIDTH / span;
  const highest = timed.reduce<(typeof timed)[number] | null>(
    (best, day) => (best === null || day.median_seconds > best.median_seconds ? day : best),
    null,
  );
  const summary =
    timed.length === 0
      ? `${label}: no timed days in this window`
      : `${label}, daily median from ${days[0].day} to ${days[days.length - 1].day}: ` +
        `first ${duration(timed[0].median_seconds)}, last ${duration(timed[timed.length - 1].median_seconds)}, ` +
        `highest ${duration(highest?.median_seconds ?? null)} on ${highest?.day}`;
  const budgetY = budgetSeconds ? HEIGHT - (budgetSeconds / scaleTop) * HEIGHT : null;
  const newestFirst = [...days].reverse();
  const listed = showAll ? newestFirst : newestFirst.slice(0, RECENT_DAYS);
  const earlier = days.length - RECENT_DAYS;

  return (
    <div className="wsm-trend">
      <div className="wsm-trend-plot">
        <svg
          className="wsm-trend-chart"
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={summary}
        >
          {days.map((day) => {
            if (day.median_seconds === null) return null;
            const height = Math.max((day.median_seconds / scaleTop) * HEIGHT, 1);
            return (
              <rect
                key={day.day}
                className="wsm-bar"
                x={dayOffset(days[0].day, day.day) * slot + GAP / 2}
                y={HEIGHT - height}
                width={Math.max(slot - GAP, 1)}
                height={height}
              >
                <title>{`${day.day}: median ${duration(day.median_seconds)} over ${day.runs}`}</title>
              </rect>
            );
          })}
          {budgetY !== null ? <line className="wsm-budget" x1={0} x2={WIDTH} y1={budgetY} y2={budgetY} /> : null}
        </svg>
        {budgetSeconds && budgetY !== null ? (
          <span className="wsm-budget-label" style={{ top: `${(budgetY / HEIGHT) * 100}%` }}>
            {duration(budgetSeconds)} budget
          </span>
        ) : null}
      </div>
      <div className="wsm-trend-axis" aria-hidden="true">
        <span>{days[0]?.day}</span>
        <span>{highest ? `peak ${duration(highest.median_seconds)}` : ""}</span>
        <span>{days[days.length - 1]?.day}</span>
      </div>
      <details className="wsm-daily">
        <summary>Daily numbers</summary>
        <div className="wsd-table-wrap">
          <table className="wsd-table">
            <caption className="visually-hidden">{label} per UTC day, newest first</caption>
            <thead>
              <tr>
                <th scope="col" aria-sort="descending">
                  Day (UTC)
                </th>
                <th scope="col" className="wsm-num">
                  {runsLabel}
                </th>
                <th scope="col" className="wsm-num">
                  {failedLabel}
                </th>
                <th scope="col" className="wsm-num">
                  Median time
                </th>
                {showTests ? (
                  <th scope="col" className="wsm-num">
                    Median tests
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody>
              {listed.map((day) => (
                <tr key={day.day}>
                  <td data-label="Day (UTC)" className="wsd-mono">
                    {day.day}
                  </td>
                  <td data-label={runsLabel} className="wsm-num">
                    {day.runs}
                  </td>
                  <td data-label={failedLabel} className="wsm-num">
                    {day.failed}
                  </td>
                  <td data-label="Median time" className="wsm-num">
                    {day.median_seconds === null ? "—" : duration(day.median_seconds)}
                  </td>
                  {showTests ? (
                    <td data-label="Median tests" className="wsm-num">
                      {day.median_tests === null ? "—" : Math.round(day.median_tests)}
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {earlier > 0 ? (
          <Button variant="secondary" compact aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
            {showAll ? `Show the last ${RECENT_DAYS} days only` : `Show ${earlier} earlier days`}
          </Button>
        ) : null}
      </details>
    </div>
  );
}
