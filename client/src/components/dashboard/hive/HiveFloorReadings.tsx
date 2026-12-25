/**
 * What the floor costs, on the seam that already existed.
 *
 * `lg-hive-workplace-900`, R26. The clock's cost is measured rather than
 * asserted, and the place to read it is the `?hiveDebug` / Alt+G seam
 * `HiveCssFloor` has carried since the walk-grid calibration work.
 *
 * "Elements repositioned per frame" stands in for "draw calls": this floor is
 * DOM and CSS, so there is no canvas, no GPU submission and no draw call, and a
 * literal count would need the Pixi floor (`lg-hive-workplace-72`'s scope).
 */

import type { FloorDebugReadings } from "./useFloorMotion";

/** Milliseconds, or an em-dash where the loop has not run — never a zero. */
function ms(value: number | null): string {
  return value === null ? "—" : `${value} ms`;
}

export function HiveFloorReadings({ readings }: { readings: FloorDebugReadings }) {
  const rows: { key: string; text: string }[] = [
    { key: "tier", text: `tier ${readings.tier} fps` },
    { key: "frame-p50", text: `frame p50 ${ms(readings.frameP50)}` },
    { key: "frame-p95", text: `frame p95 ${ms(readings.frameP95)}` },
    { key: "bodies", text: `bodies ${readings.bodies}` },
    {
      key: "desks",
      text: `desks ${readings.desksOccupied} of ${readings.desksAvailable}`,
    },
    { key: "repositioned", text: `repositioned ${readings.repositioned}` },
  ];

  return (
    <div className="hive-floor-readings" aria-label="Floor cost readings">
      {rows.map((row) => (
        <span
          key={row.key}
          className="hive-floor-readings__value"
          data-testid="hive-debug-reading"
          data-reading={row.key}
          title={row.text}
        >
          {row.text}
        </span>
      ))}
    </div>
  );
}
