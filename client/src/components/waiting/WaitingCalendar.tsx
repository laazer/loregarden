import { useMemo, useState } from "react";

import { waitDay, type WaitingRow } from "../../api/waitingApi";
import { addMonths, monthGridDays, parseDate, sameDay, startOfMonth } from "../../lib/calendarDates";
import { MonthGrid } from "../calendar/MonthGrid";
import { Button } from "../ui/Button";
import { WaitRow } from "./WaitRow";
import { NothingYet } from "../garden/GardenState";

function rowDay(row: WaitingRow): Date | null {
  return row.wait ? parseDate(waitDay(row.wait)) : null;
}

/**
 * The dated waits on a month grid, each on the local day it wakes. Opening a
 * day lists its waits below the grid, with their actions.
 */
export function WaitingCalendar({
  rows,
  workspaceSlug,
  onChanged,
}: {
  rows: WaitingRow[];
  workspaceSlug: string;
  onChanged: () => void;
}) {
  // Open on the month of the first wait still ahead, else this month.
  const [cursor, setCursor] = useState<Date>(() => {
    const ahead = rows.find((row) => !row.wait?.overdue);
    return startOfMonth((ahead && rowDay(ahead)) || new Date());
  });
  const [openDay, setOpenDay] = useState<Date | null>(null);
  const days = useMemo(() => monthGridDays(cursor), [cursor]);
  const dayRows = openDay ? rows.filter((row) => {
    const at = rowDay(row);
    return at ? sameDay(at, openDay) : false;
  }) : [];

  return (
    <section className="waiting-calendar" aria-labelledby="waiting-calendar-title">
      <header className="waiting-section-head">
        <h2 id="waiting-calendar-title">
          {cursor.toLocaleDateString(undefined, { month: "long", year: "numeric" })}
        </h2>
        <div className="waiting-calendar-nav" role="group" aria-label="Month">
          <Button variant="secondary" compact onClick={() => setCursor((c) => addMonths(c, -1))}>
            Previous
          </Button>
          <Button variant="secondary" compact onClick={() => setCursor(startOfMonth(new Date()))}>
            Today
          </Button>
          <Button variant="secondary" compact onClick={() => setCursor((c) => addMonths(c, 1))}>
            Next
          </Button>
        </div>
      </header>
      <MonthGrid
        days={days}
        cursor={cursor}
        items={rows}
        noun="wait"
        label="Wake dates"
        dayOf={rowDay}
        itemKey={(row) => row.key}
        selectedDay={openDay}
        onOpenDay={setOpenDay}
        onLeaveMonth={(towards, day) => {
          setCursor((c) => addMonths(c, towards));
          setOpenDay(day);
        }}
        renderItem={(row) => (
          <span
            className={`lg-primitive-calendar-event waiting-chip${row.wait?.overdue ? " waiting-chip--overdue" : ""}`}
            title={`${row.ticket.external_id}: ${row.text}`}
          >
            <span>{row.ticket.external_id}</span>
          </span>
        )}
      />
      {openDay ? (
        <div className="waiting-day" aria-live="polite">
          <h3>
            {openDay.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}
          </h3>
          {dayRows.length === 0 ? (
            <NothingYet line title="Nothing wakes on this day" action={null} />
          ) : (
            <ul className="waiting-list">
              {dayRows.map((row) => (
                <WaitRow key={row.key} row={row} workspaceSlug={workspaceSlug} onChanged={onChanged} />
              ))}
            </ul>
          )}
        </div>
      ) : (
        <p className="waiting-empty-note">
          {rows.length === 0
            ? "No wait has a date. Give one a date to see it here."
            : "Choose a day, or use the arrow keys and Enter, to list its waits."}
        </p>
      )}
    </section>
  );
}
