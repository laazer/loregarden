import { useMemo, useState } from "react";

import type { FileTiming } from "../../api/workspaceMetricsApi";
import { fileChange, sortFileTimings, type FileSortKey } from "../../lib/workspaceMetrics";
import { Button } from "../ui/Button";

interface SlowestFilesTableProps {
  rows: FileTiming[];
  compareDays: number;
}

interface Column {
  key: FileSortKey;
  label: string;
  numeric: boolean;
}

function seconds(value: number | null): string {
  return value === null ? "—" : `${value.toFixed(1)}s`;
}

/**
 * The files a regression is found in: each file's test seconds in pre-push
 * runs, the recent window beside the one before. Sorted by how much the
 * median grew, because the question is "where did it get slower", not
 * "what was always slow"; every column header re-sorts.
 */
export function SlowestFilesTable({ rows, compareDays }: SlowestFilesTableProps) {
  const [sortKey, setSortKey] = useState<FileSortKey>("change");
  const [descending, setDescending] = useState(true);
  const sorted = useMemo(() => sortFileTimings(rows, sortKey, descending), [rows, sortKey, descending]);
  const columns: Column[] = [
    { key: "file", label: "File", numeric: false },
    { key: "runs", label: "Runs", numeric: true },
    { key: "recent", label: `Median, last ${compareDays} days`, numeric: true },
    { key: "previous", label: `Median, ${compareDays} days before`, numeric: true },
    { key: "change", label: "Change", numeric: true },
    { key: "max", label: "Slowest run", numeric: true },
  ];
  const sortBy = (key: FileSortKey) => {
    if (key === sortKey) {
      setDescending(!descending);
    } else {
      setSortKey(key);
      setDescending(key !== "file");
    }
  };

  if (sorted.length === 0) return null;
  return (
    <div className="wsd-table-wrap">
      <table className="wsd-table">
        <caption className="visually-hidden">Slowest test files in pre-push runs</caption>
        <thead>
          <tr>
            {columns.map((column) => {
              const active = column.key === sortKey;
              const direction = descending ? "descending" : "ascending";
              return (
                <th
                  key={column.key}
                  scope="col"
                  className={column.numeric ? "wsm-num" : undefined}
                  aria-sort={active ? direction : "none"}
                >
                  <Button
                    variant="plain"
                    className="wsm-sort"
                    aria-pressed={active}
                    onClick={() => sortBy(column.key)}
                  >
                    {column.label}
                    <span aria-hidden="true">{active ? (descending ? " ↓" : " ↑") : ""}</span>
                  </Button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row) => (
            <tr key={row.file}>
              <td data-label="File" className="wsd-mono">
                {row.file}
              </td>
              <td data-label="Runs" className="wsm-num">
                {row.runs}
              </td>
              <td data-label={`Median, last ${compareDays} days`} className="wsm-num">
                {seconds(row.recent_median_seconds)}
              </td>
              <td data-label={`Median, ${compareDays} days before`} className="wsm-num">
                {seconds(row.previous_median_seconds)}
              </td>
              <td data-label="Change" className="wsm-num">
                {fileChange(row)}
              </td>
              <td data-label="Slowest run" className="wsm-num">
                {seconds(row.max_seconds)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
