import { useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { addDays, sameDay } from "../../lib/calendarDates";
import "./MonthGrid.css";

/** How many items a day cell lists before it says "+N more". */
const SHOWN_PER_DAY = 3;

const STEP: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };

export interface MonthGridProps<T> {
  /** The days drawn, a whole number of weeks, Sunday first (`monthGridDays`). */
  days: Date[];
  /** Any day in the month shown; days outside it are muted. */
  cursor: Date;
  items: T[];
  /** The local day an item sits on, or null to leave it off the grid. */
  dayOf: (item: T) => Date | null;
  itemKey: (item: T, index: number) => string;
  renderItem: (item: T) => ReactNode;
  /** Names the count a cell reads out: "wait" reads "2 waits". */
  noun?: string;
  /** Enter or Space on a day, or a click on it. Without it a day opens nothing. */
  onOpenDay?: (day: Date) => void;
  /** The day whose list is open, marked selected. */
  selectedDay?: Date | null;
  /** Moving off the first or last day asks the caller to turn the month. */
  onLeaveMonth?: (towards: -1 | 1, day: Date) => void;
  label?: string;
}

/**
 * A month as a grid of days, each listing what falls on it.
 *
 * Shared by the chat calendar primitive and the Waiting page, so one keyboard
 * model serves both: the grid holds a single tab stop, the arrows move it a day
 * or a week, and Enter or Space opens the day when the caller listens.
 */
export function MonthGrid<T>({
  days,
  cursor,
  items,
  dayOf,
  itemKey,
  renderItem,
  noun = "item",
  onOpenDay,
  selectedDay,
  onLeaveMonth,
  label = "Month",
}: MonthGridProps<T>) {
  const today = new Date();
  const [focused, setFocused] = useState<Date>(() => selectedDay ?? today);
  const cells = useRef(new Map<string, HTMLDivElement>());
  const active = days.find((day) => sameDay(day, focused)) ?? days[0];

  const move = (day: Date) => {
    setFocused(day);
    cells.current.get(day.toDateString())?.focus();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>, day: Date) => {
    const step = STEP[event.key];
    if (step !== undefined) {
      event.preventDefault();
      const target = addDays(day, step);
      if (days.some((d) => sameDay(d, target))) move(target);
      else onLeaveMonth?.(step > 0 ? 1 : -1, target);
      return;
    }
    if ((event.key === "Enter" || event.key === " ") && onOpenDay) {
      event.preventDefault();
      onOpenDay(day);
    }
  };

  const weeks = Array.from({ length: Math.ceil(days.length / 7) }, (_, w) =>
    days.slice(w * 7, w * 7 + 7),
  );

  return (
    <div className="lg-primitive-calendar-grid" role="grid" aria-label={label}>
      {weeks.map((week) => (
        <div key={week[0].toDateString()} role="row" className="lg-calendar-week-row">
          {week.map((day) => {
            const dayItems = items.filter((item) => {
              const at = dayOf(item);
              return at ? sameDay(at, day) : false;
            });
            const muted = day.getMonth() !== cursor.getMonth();
            const isToday = sameDay(day, today);
            const selected = selectedDay ? sameDay(day, selectedDay) : false;
            const count = dayItems.length;
            return (
              <div
                key={day.toDateString()}
                ref={(node) => {
                  if (node) cells.current.set(day.toDateString(), node);
                  else cells.current.delete(day.toDateString());
                }}
                role="gridcell"
                tabIndex={sameDay(day, active) ? 0 : -1}
                aria-selected={selected}
                aria-label={`${day.toLocaleDateString(undefined, {
                  weekday: "long",
                  month: "long",
                  day: "numeric",
                })}${count ? `, ${count} ${noun}${count === 1 ? "" : "s"}` : ""}`}
                onKeyDown={(event) => onKeyDown(event, day)}
                onFocus={() => setFocused(day)}
                onClick={onOpenDay ? () => onOpenDay(day) : undefined}
                className={[
                  "lg-primitive-calendar-cell",
                  muted ? "lg-primitive-calendar-cell--muted" : "",
                  isToday ? "lg-primitive-calendar-cell--today" : "",
                  selected ? "lg-primitive-calendar-cell--selected" : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
              >
                <div className="lg-primitive-calendar-daynum" aria-hidden>
                  {day.getDate()}
                </div>
                {dayItems.slice(0, SHOWN_PER_DAY).map((item, i) => (
                  <div key={itemKey(item, i)}>{renderItem(item)}</div>
                ))}
                {count > SHOWN_PER_DAY ? (
                  <span className="lg-primitive-calendar-more">+{count - SHOWN_PER_DAY} more</span>
                ) : null}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}
