import { Link } from "react-router-dom";

import type { LibraryRow } from "../../api/referenceLibraryApi";
import { initiativePath, memoryPath } from "../../lib/appNavigation";
import { recordFocusIntent } from "../../lib/focusIntent";
import {
  STATE_LABELS,
  licenceUse,
  upstreamChange,
  shortDate,
  type LibrarySort,
  type LibrarySortKey,
} from "../../lib/referenceLibrary";
import { pushToast } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { InitiativeUnlink } from "./ReferenceInitiativeUnlink";
import { KeepOrDrop } from "./ReferenceKeepDrop";
import { ReferenceSourceDelete } from "./ReferenceSourceDelete";
import "./ReferenceAreas.css";

interface Column {
  key: string;
  label: string;
  sort?: LibrarySortKey;
  numeric?: boolean;
}

const COLUMNS: Column[] = [
  { key: "name", label: "Source", sort: "name" },
  { key: "state", label: "State", sort: "state" },
  { key: "licence", label: "Use" },
  { key: "passes", label: "Passes", sort: "passes", numeric: true },
  { key: "tickets", label: "Tickets", sort: "tickets", numeric: true },
  { key: "last_read", label: "Last reviewed", sort: "last_read" },
  { key: "upstream", label: "Repo updated", sort: "upstream" },
  { key: "since_review", label: "Since review", sort: "since_review" },
  // Unsortable: a column of identical menus compares nothing.
  { key: "actions", label: "Actions" },
];

/**
 * One row per source. The name opens it; everything else is for comparing. A
 * source that also serves other workspaces says so under its name — a column
 * would repeat the workspace already picked above on every row.
 */
export function ReferenceLibraryTable({
  rows,
  sort,
  onSort,
  selectedId,
  search,
  workspace,
}: {
  rows: LibraryRow[];
  sort: LibrarySort;
  onSort: (key: LibrarySortKey) => void;
  selectedId: string | null;
  search: string;
  workspace: string;
}) {
  const columns = COLUMNS;
  return (
    <table className="rl-table">
      <thead>
        <tr>
          {columns.map((column) =>
            column.sort ? (
              <th
                key={column.key}
                scope="col"
                className={`rl-col-${column.key}${column.numeric ? " rl-num" : ""}`}
                aria-sort={sort.key === column.sort ? sort.dir : "none"}
              >
                <Button variant="plain" className="rl-sort" onClick={() => onSort(column.sort as LibrarySortKey)}>
                  {column.label}
                  <span aria-hidden className="rl-sort-mark">
                    {sort.key === column.sort ? (sort.dir === "ascending" ? "↑" : "↓") : ""}
                  </span>
                </Button>
              </th>
            ) : (
              // `aria-sort="none"` for the same reason the sortable ones carry it in
              // their unsorted state: a column with no value in it says so,
              // rather than leaving a reader to infer it from the absence.
              <th key={column.key} scope="col" className={`rl-col-${column.key}`} aria-sort="none">
                {column.label}
              </th>
            ),
          )}
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          const selected = row.id === selectedId;
          return (
            <tr key={row.id} className={selected ? "rl-row--selected" : undefined}>
              <td className="rl-col-name">
                <Link
                  id={`rl-source-${row.id}`}
                  className="rl-name"
                  to={{ pathname: memoryPath("library", row.id), search }}
                  aria-current={selected ? "true" : undefined}
                  onClick={(event) => recordFocusIntent(row.id, event.currentTarget)}
                >
                  {row.name}
                </Link>
                <span className="rl-url">{row.kind === "site" ? "site · " : ""}{row.url.replace(/^https?:\/\//, "")}</span>
                {row.discovered_by ? <span className="rl-found-for">found for {row.discovered_by}</span> : null}
                {row.description ? (
                  <span className="rl-description" title={row.description}>
                    {row.description}
                  </span>
                ) : null}
                {row.areas.length > 0 ? (
                  <span className="rl-areas" aria-label="Project areas">
                    {row.areas.map((label) => (
                      <span key={label} className="rl-area-tag">
                        {label.startsWith(`${workspace}/`) ? label.slice(workspace.length + 1) : label}
                      </span>
                    ))}
                  </span>
                ) : null}
                {row.initiatives.length > 0 ? (
                  <ul className="rl-row-initiatives" aria-label={`Initiatives following ${row.name}`}>
                    {row.initiatives.map((initiative) => (
                      <li key={initiative.id} className="rl-row-initiative">
                        <Link className="rl-initiative-tag" to={initiativePath(initiative.id)} title={initiative.title}>
                          {initiative.external_id}
                        </Link>
                        <InitiativeUnlink
                          sourceId={row.id}
                          initiative={initiative}
                          onUnlinked={(message) => pushToast({ tone: "success", title: message })}
                        />
                      </li>
                    ))}
                  </ul>
                ) : null}
                {row.workspaces.length > 1 ? (
                  <span className="rl-also">
                    also for {row.workspaces.filter((slug) => slug !== workspace).join(", ")}
                  </span>
                ) : null}
              </td>
              <td className="rl-col-state">
                <span className={`rl-state-badge rl-state-badge--${row.state}`}>{STATE_LABELS[row.state]}</span>
                {row.state === "awaiting_approval" ? <KeepOrDrop source={row} /> : null}
              </td>
              <td className="rl-col-licence" title={row.licence_name || undefined}>
                {licenceUse(row)}
              </td>
              <td className="rl-col-passes rl-num">
                {row.passes}
                <span className="rl-unit">{row.passes === 1 ? " pass" : " passes"}</span>
              </td>
              <td className="rl-col-tickets rl-num">
                {row.tickets}
                <span className="rl-unit">{row.tickets === 1 ? " ticket" : " tickets"}</span>
                {row.unresolved_refs > 0 ? (
                  <span className="rl-unresolved">+{row.unresolved_refs} unmatched</span>
                ) : null}
              </td>
              <td className="rl-col-last_read">{shortDate(row.last_read_at)}</td>
              <td className="rl-col-upstream">{shortDate(row.upstream_committed_at)}</td>
              <td className={`rl-col-since_review rl-change--${row.kind === "repo" ? upstreamChange(row).tone : "unknown"}`}>
                {row.kind === "repo" ? upstreamChange(row).short : "—"}
              </td>
              <td className="rl-col-actions">
                <ReferenceSourceDelete source={row} />
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
