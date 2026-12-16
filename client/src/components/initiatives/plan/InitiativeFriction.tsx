import { useQuery } from "@tanstack/react-query";
import { Fragment, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../../../api/client";
import type {
  FrictionGroup,
  FrictionIncompleteRow,
  FrictionLoopRow,
  FrictionRollUp,
} from "../../../api/initiativeApi";
import { ticketPath } from "../../../lib/appNavigation";
import { formatDay } from "../../../lib/scheduleFormat";
import { describeError } from "../../../state/toastStore";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";

/**
 * Which loops under this initiative keep forcing a person to step in, how often,
 * and which workspace owns the fix.
 *
 * That sentence is the whole surface: if the panel cannot be read back as it,
 * nothing it renders is done. Loops come from the plan payload the page already
 * polls (`InitiativePlan.friction`), so this tab has no load of its own and the
 * plan's own skeleton and error pane are its loading and panel-level states. A
 * loop's individual evidence records are a separate read, made on expand — the
 * plan is re-requested every 30 seconds and the largest initiative's subtree
 * already holds 14,511 artifacts, so they are never embedded in it.
 *
 * Filing is done over MCP during a run, so the surface is read-only: nothing
 * here has a draft to preserve, which is why neither failure notice is
 * dismissible.
 */

/** Measured at ~50 loops over 4 workspace groups; past this a group is on request. */
const ROWS_PER_GROUP = 12;

/** Under this a fetch reads as instant, and a skeleton would be a flash. */
const SKELETON_WAIT_MS = 200;

const SKELETON_ROWS = 3;

type SortKey = "loop" | "role" | "cheapest_exit" | "evidence_count" | "last_seen_at";
type SortDir = "ascending" | "descending";

interface Sort {
  key: SortKey;
  dir: SortDir;
}

/** Columns in the order the design put them; `numeric` is right-aligned tabular. */
const COLUMNS: { key: SortKey; label: string; numeric?: boolean }[] = [
  { key: "loop", label: "Loop" },
  { key: "role", label: "Role" },
  { key: "cheapest_exit", label: "Cheapest exit" },
  { key: "evidence_count", label: "Evidence", numeric: true },
  { key: "last_seen_at", label: "Last seen" },
];

const DEFAULT_SORT: Sort = { key: "evidence_count", dir: "descending" };

const EMPTY =
  "No friction has been filed under this initiative yet. An agent files one during any run " +
  "without creating a ticket; records appear here grouped by the workspace that owns the fix.";

/** The two answers AC5 asks a record to name, read back for the operator. */
function missingAnswers(missing: string[]): string {
  // Both missing is named as both rather than as a list of the two: a record
  // that named neither is one state, and spelling it out twice reads as two.
  if (missing.length > 1) return "both answers are missing";
  return `no ${missing[0] ?? "answer"}`;
}

/** Name, role and exit — the three AC8 says the filter narrows by. */
function matchesFilter(loop: FrictionLoopRow, needle: string): boolean {
  if (!needle) return true;
  const hay = [loop.loop, loop.role, loop.cheapest_exit, ...loop.later_exits].join(" ").toLowerCase();
  return hay.includes(needle);
}

function compare(a: FrictionLoopRow, b: FrictionLoopRow, sort: Sort): number {
  const flip = sort.dir === "descending" ? -1 : 1;
  if (sort.key === "evidence_count") {
    const by = (a.evidence_count - b.evidence_count) * flip;
    // The server's own tie-breaks, so the default order is its answer exactly.
    if (by !== 0) return by;
    const seen = a.last_seen_at.localeCompare(b.last_seen_at) * -1;
    return seen !== 0 ? seen : a.loop_key.localeCompare(b.loop_key);
  }
  const by = a[sort.key].localeCompare(b[sort.key]) * flip;
  return by !== 0 ? by : a.loop_key.localeCompare(b.loop_key);
}

/** The skeleton rows a slow evidence read shows, named for a screen reader. */
function EvidenceSkeleton() {
  return (
    <div className="friction-ev-loading" aria-busy="true" aria-label="Loading this loop's evidence">
      {Array.from({ length: SKELETON_ROWS }, (_unused, n) => (
        <div key={n} className="plan-skeleton friction-ev-skeleton" />
      ))}
    </div>
  );
}

/**
 * One loop's filings, fetched when the row opens and kept afterwards.
 *
 * Its failure stays here rather than on the page: the counts above it come from
 * the plan payload and are still the plan's own answer, so a notice that
 * displaced them would make the operator distrust numbers that are fine.
 */
function LoopEvidence({
  initiativeId,
  loop,
  onBusy,
}: {
  initiativeId: string;
  loop: FrictionLoopRow;
  onBusy: (busy: boolean) => void;
}) {
  const evidence = useQuery({
    queryKey: ["initiatives", initiativeId, "friction", loop.loop_key],
    queryFn: () => api.frictionEvidence(initiativeId, loop.loop_key),
    staleTime: 30_000,
    // Rendered on the row with its own Retry; a toast would leave the operator
    // nothing to act on next to the counts it qualifies.
    meta: { suppressErrorToast: true },
  });

  const fetching = evidence.isFetching;
  useEffect(() => {
    onBusy(fetching);
  }, [fetching, onBusy]);
  useEffect(() => () => onBusy(false), [onBusy]);

  // Nothing at all under ~200ms: a skeleton that flashes is noise, not news.
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!fetching) {
      setSlow(false);
      return undefined;
    }
    const timer = setTimeout(() => setSlow(true), SKELETON_WAIT_MS);
    return () => clearTimeout(timer);
  }, [fetching]);

  if (fetching && !evidence.data) return slow ? <EvidenceSkeleton /> : null;

  if (evidence.isError && !fetching) {
    return (
      <p className="plan-alert" role="alert">
        This loop&apos;s evidence could not be loaded: {describeError(evidence.error)}. The counts above are still
        accurate.{" "}
        <Button variant="plain" className="plan-inline-btn" onClick={() => void evidence.refetch()}>
          Retry
        </Button>
      </p>
    );
  }

  if (!evidence.data) return null;

  return (
    <ul className="friction-ev-list">
      {evidence.data.evidence.map((record) => (
        <li key={`${record.run_id}-${record.created_at}`} className="friction-ev">
          <Link className="plan-link friction-ev-ticket" to={ticketPath(record.ticket_external_id)}>
            <span className="plan-mono">{record.ticket_external_id}</span> {record.ticket_title}
          </Link>
          <p className="friction-ev-what">{record.what_was_manual}</p>
          <p className="plan-muted friction-ev-meta">
            {record.run_id} ·{" "}
            {record.should_the_system_have_handled_it
              ? "the system should have handled it"
              : "a person was the right answer"}{" "}
            · {formatDay(record.created_at.slice(0, 10))}
            {record.disagreement ? (
              <>
                {" · "}
                <span className="friction-ev-disagreement">{record.disagreement}</span>
              </>
            ) : null}
          </p>
        </li>
      ))}
    </ul>
  );
}

/**
 * One loop, and the panel's single signature move: a ranked chip naming the
 * cheapest exit in the ladder that could still close it, with the later exits
 * muted behind it. The row's name is its only control — a disclosure, with no
 * second control competing with it.
 */
function LoopRow({ initiativeId, loop }: { initiativeId: string; loop: FrictionLoopRow }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const toggle = () => {
    // A second activation while the read is in flight is refused, rather than
    // firing a second request for the same rows.
    if (busy) return;
    setOpen((current) => !current);
  };

  return (
    <Fragment>
      <tr>
        <th scope="row" className="friction-loop-name">
          <Button
            variant="plain"
            className="plan-link friction-toggle"
            aria-expanded={open}
            aria-controls={`friction-evidence-${loop.loop_key}`}
            aria-busy={busy ? "true" : undefined}
            onClick={toggle}
            onKeyDown={(event) => {
              if (event.key !== "Escape" || !open) return;
              event.stopPropagation();
              setOpen(false);
            }}
          >
            {loop.loop}
          </Button>
        </th>
        <td className="friction-role">{loop.role}</td>
        <td className="friction-exits">
          <span className="friction-chip">{loop.cheapest_exit}</span>
          {loop.later_exits.map((exit) => (
            <span key={exit} className="friction-chip friction-chip-muted">
              {exit}
            </span>
          ))}
        </td>
        <td className="plan-progress friction-count">{loop.evidence_count}</td>
        <td className="friction-seen">{formatDay(loop.last_seen_at.slice(0, 10))}</td>
      </tr>
      {open ? (
        <tr className="friction-ev-row">
          <td colSpan={COLUMNS.length} id={`friction-evidence-${loop.loop_key}`}>
            <LoopEvidence initiativeId={initiativeId} loop={loop} onBusy={setBusy} />
          </td>
        </tr>
      ) : null}
    </Fragment>
  );
}

function GroupTable({
  initiativeId,
  group,
  loops,
  sort,
  onSort,
}: {
  initiativeId: string;
  group: FrictionGroup;
  loops: FrictionLoopRow[];
  sort: Sort;
  onSort: (key: SortKey) => void;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? loops : loops.slice(0, ROWS_PER_GROUP);
  return (
    <section className="friction-group">
      <h3 className="friction-group-head">
        <span className="plan-mono">{group.workspace_slug}</span>{" "}
        <span className="plan-muted">
          {group.loop_count} {group.loop_count === 1 ? "loop" : "loops"}
        </span>
      </h3>
      <table className="plan-table friction-table" aria-label={`${group.workspace_slug} — ${group.loop_count} loops`}>
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th
                key={column.key}
                scope="col"
                className={column.numeric ? "friction-num" : undefined}
                aria-sort={sort.key === column.key ? sort.dir : "none"}
              >
                <Button
                  variant="plain"
                  className={`friction-sort${sort.key === column.key ? ` sorted-${sort.dir}` : ""}`}
                  onClick={() => onSort(column.key)}
                >
                  {column.label}
                </Button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((loop) => (
            <LoopRow key={loop.loop_key} initiativeId={initiativeId} loop={loop} />
          ))}
        </tbody>
      </table>
      {all || loops.length <= ROWS_PER_GROUP ? null : (
        <Button variant="plain" className="plan-inline-btn" onClick={() => setAll(true)}>
          Show all {loops.length} loops in {group.workspace_slug}
        </Button>
      )}
    </section>
  );
}

/**
 * Records that named no outside judge, no improvement metric, or neither.
 *
 * One line above the groups and never a loop row: a record nobody can act on
 * rendered as a loop with a count of nought reads as a measured nought.
 */
function IncompleteRecords({ rows }: { rows: FrictionIncompleteRow[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="friction-incomplete">
      <Button
        variant="plain"
        className="plan-inline-btn friction-incomplete-toggle"
        aria-expanded={open}
        aria-controls="friction-incomplete-list"
        onClick={() => setOpen((current) => !current)}
      >
        {rows.length} {rows.length === 1 ? "record is" : "records are"} not actionable yet
      </Button>
      {open ? (
        <ul id="friction-incomplete-list" className="friction-incomplete-list">
          {rows.map((row) => (
            <li key={`${row.ticket_external_id}-${row.loop}`}>
              <Link className="plan-link" to={ticketPath(row.ticket_external_id)}>
                <span className="plan-mono">{row.ticket_external_id}</span> {row.loop}
              </Link>{" "}
              <span className="plan-muted">{missingAnswers(row.missing)}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function InitiativeFriction({
  initiativeId,
  friction,
}: {
  initiativeId: string;
  friction: FrictionRollUp;
}) {
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState<Sort>(DEFAULT_SORT);

  const needle = filter.trim().toLowerCase();
  const groups = useMemo(
    () =>
      friction.groups
        .map((group) => ({ group, loops: group.loops.filter((loop) => matchesFilter(loop, needle)) }))
        // A group the filter emptied is not rendered as a heading with a nought
        // beside it: the operator asked to see what matches, not what does not.
        .filter((entry) => entry.loops.length > 0)
        .map((entry) => ({ ...entry, loops: [...entry.loops].sort((a, b) => compare(a, b, sort)) })),
    [friction.groups, needle, sort],
  );

  if (friction.groups.length === 0 && friction.incomplete.length === 0) {
    return (
      <div className="plan-empty friction-panel">
        <p>{EMPTY}</p>
      </div>
    );
  }

  const shownLoops = groups.reduce((sum, entry) => sum + entry.loops.length, 0);
  const onSort = (key: SortKey) =>
    setSort((current) =>
      current.key === key
        ? { key, dir: current.dir === "descending" ? "ascending" : "descending" }
        : { key, dir: key === "evidence_count" ? "descending" : "ascending" },
    );

  return (
    <div className="friction-panel">
      {friction.incomplete.length ? <IncompleteRecords rows={friction.incomplete} /> : null}
      {friction.groups.length ? (
        // Present at every volume: the measured loop count straddles the
        // long-list threshold, and a filter that appears and disappears between
        // 30-second polls is worse than one that is always there.
        <div className="friction-filter">
          <label className="visually-hidden" htmlFor="friction-filter">
            Filter loops by name, role or exit
          </label>
          <Input
            id="friction-filter"
            value={filter}
            placeholder="Filter by name, role or exit"
            onChange={(event) => setFilter(event.target.value)}
          />
          <span className="plan-muted friction-filter-count">
            {shownLoops} of {friction.total_loops} loops
          </span>
        </div>
      ) : null}
      <div className="plan-groups">
        {groups.map((entry) => (
          <GroupTable
            key={entry.group.workspace_slug}
            initiativeId={initiativeId}
            group={entry.group}
            loops={entry.loops}
            sort={sort}
            onSort={onSort}
          />
        ))}
      </div>
    </div>
  );
}
