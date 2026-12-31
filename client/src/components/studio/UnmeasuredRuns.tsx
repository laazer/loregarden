import "./StudioIndex.css";

/**
 * Says that some past runs are in no rule-break count on the page. A run is counted
 * once the server has recorded what it did; until then a low count, or a zero, may
 * only mean nobody has looked.
 */
export function UnmeasuredRuns({ count = 0 }: { count?: number }) {
  if (count === 0) return null;
  return (
    <p className="studio-index-note" role="status">
      {count.toLocaleString()} past {count === 1 ? "run is" : "runs are"} not measured yet, so
      rule-break counts may be low.
    </p>
  );
}
