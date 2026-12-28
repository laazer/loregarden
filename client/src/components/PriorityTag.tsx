import { priorityStyle } from "../lib/ticketStates";

/**
 * A ticket's priority as the app's drawn leaf (`--leaf-mask`, the leaf on the
 * ticket-part vine and in Baxter's garden), red for 1, amber for 2, leaf green for
 * 3, with the number on the blade. The number reads without the colour, and a
 * screen reader hears the label.
 *
 * It replaced a signal-bars glyph, hidden from screen readers, then a square
 * P-tag, then a pill with leaf corners.
 */
export function PriorityTag({ priority, className }: { priority: number | undefined; className?: string }) {
  const prio = priorityStyle(priority);
  return (
    <span
      className={["prio", `prio--${prio.code.toLowerCase()}`, className].filter(Boolean).join(" ")}
      role="img"
      title={`Priority ${prio.label}`}
      aria-label={`Priority ${prio.label}`}
    >
      <span className="prio-num">{prio.code.slice(1)}</span>
    </span>
  );
}
