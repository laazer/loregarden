/**
 * Calendar-day arithmetic in the operator's zone, shared by every month grid.
 *
 * A calendar is about local days: a wait due "2027-01-18" is due on the 18th
 * wherever the operator is, so a bare date is read as that local day and never
 * as UTC midnight, which is the 17th west of Greenwich.
 */

export function startOfMonth(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), 1);
}

export function addDays(date: Date, days: number): Date {
  const next = new Date(date);
  next.setDate(next.getDate() + days);
  return next;
}

export function addMonths(date: Date, months: number): Date {
  return new Date(date.getFullYear(), date.getMonth() + months, 1);
}

export function sameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A date or instant as a Date; a bare `yyyy-mm-dd` is that day in the operator's zone. */
export function parseDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const dateOnly = DATE_ONLY.exec(value);
  if (dateOnly) {
    return new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]));
  }
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** A local day as `yyyy-mm-dd`, the form a date input and the server both take. */
export function isoDay(day: Date): string {
  const month = String(day.getMonth() + 1).padStart(2, "0");
  const date = String(day.getDate()).padStart(2, "0");
  return `${day.getFullYear()}-${month}-${date}`;
}

/** The six weeks a month grid shows for the month holding `cursor`, Sunday first. */
export function monthGridDays(cursor: Date): Date[] {
  const start = startOfMonth(cursor);
  const gridStart = addDays(start, -start.getDay());
  return Array.from({ length: 42 }, (_, i) => addDays(gridStart, i));
}
