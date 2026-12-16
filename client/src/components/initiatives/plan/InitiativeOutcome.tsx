import { Fragment, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import type {
  OutcomeRollUp,
  OutcomeWindowCounts,
  WrongResultGroup,
  WrongResultRow,
} from "../../../api/initiativeApi";
import { ticketPath } from "../../../lib/appNavigation";
import { formatDay } from "../../../lib/scheduleFormat";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";

/**
 * What this initiative completed that turned out to be wrong, and whether its
 * falling friction count is progress or abandonment.
 *
 * That sentence is the whole surface. The Friction tab one arrow key away
 * counts EFFORT — every place a person had to step in — and a ticket that ran
 * smoothly, needed nobody and landed wrong produces no friction record at all.
 * This panel is the other half of that reading, which is why the band above the
 * groups carries both counts and never one alone.
 *
 * Everything here comes from `InitiativePlan.outcome`, the roll-up the page
 * already polls, so the panel issues no read: its loading state is the plan's
 * own first-load pane and its failure report is the plan's `StaleReadNotice`.
 * Filing is done over MCP from inside a run, so the surface is read-only — no
 * form, no modal, no write control, and nothing on it waits on a request.
 *
 * `reading` is the SERVER's word and nothing here derives a second one. Two
 * derivations of one verdict disagree the day the rule changes, and the panel
 * would print the stale answer with full confidence.
 */

/** AC9's cap, the Friction tab's `ROWS_PER_GROUP` reused deliberately. */
const ROWS_PER_GROUP = 12;

type SortKey =
  | "ticket_external_id"
  | "criterion"
  | "completed_by"
  | "discovered_by"
  | "first_seen_at";

type SortDir = "ascending" | "descending";

interface Sort {
  key: SortKey;
  dir: SortDir;
}

/** Columns in the order AC9 put them. */
const COLUMNS: { key: SortKey; label: string }[] = [
  { key: "ticket_external_id", label: "Ticket" },
  { key: "criterion", label: "Criterion claimed" },
  { key: "completed_by", label: "Completed by" },
  { key: "discovered_by", label: "Discovered by" },
  { key: "first_seen_at", label: "First seen" },
];

/** Newest first, so the record filed during this run is the one on top. */
const DEFAULT_SORT: Sort = { key: "first_seen_at", dir: "descending" };

/** AC11, verbatim. */
const EMPTY =
  "No wrong result has been recorded under this initiative yet. An agent records one during " +
  "any run, against a ticket the pipeline already completed; recording one never reopens that " +
  "ticket. Records appear here grouped by the workspace that owns the fix.";

/** The three words `OutcomeReading` has, and it has no fourth and no default. */
const READING_WORD: Record<string, string> = {
  progress: "Progress",
  may_be_measuring_abandonment: "May be measuring abandonment",
  not_enough_data: "Not enough data",
};

/** AC9's answer for a defect no criterion covered — never an empty cell. */
const UNCOVERED = "No criterion covered it";

function matchesFilter(result: WrongResultRow, needle: string): boolean {
  if (!needle) return true;
  const hay = [
    result.ticket_external_id,
    result.criterion,
    result.completed_by,
    result.discovered_by,
    result.what_was_wrong,
    result.how_discovered,
  ]
    .join(" ")
    .toLowerCase();
  return hay.includes(needle);
}

function compare(a: WrongResultRow, b: WrongResultRow, sort: Sort): number {
  const flip = sort.dir === "descending" ? -1 : 1;
  const by = a[sort.key].localeCompare(b[sort.key]) * flip;
  // Tie-broken by the record's own identity, so the order is TOTAL: two rows
  // filed in the same second must not swap places between 30-second polls.
  return by !== 0 ? by : a.result_key.localeCompare(b.result_key);
}

/**
 * The panel's one signature move: both counts for both windows, the abandoned
 * count for both, the window length, and the verdict word — on one line, in
 * every state, the empty one included.
 *
 * The word never appears without the arithmetic that produced it, and it is
 * carried by the word itself rather than by colour (WCAG AA): a coloured dot
 * passes a snapshot and tells a person who cannot separate two greens nothing.
 */
function ReadingBand({
  current,
  previous,
  windowDays,
  reading,
}: {
  current: OutcomeWindowCounts;
  previous: OutcomeWindowCounts;
  windowDays: number;
  reading: string;
}) {
  // An unknown word is printed as itself rather than silently mapped to one of
  // the three: a fourth member reaching here is a server change this panel has
  // not been taught, and showing the raw token says so where a fallback to
  // "Not enough data" would read as a measured answer.
  const word = READING_WORD[reading] ?? reading;
  const noSignal = current.wrong_results === 0 && previous.wrong_results === 0;
  const why = noSignal
    ? "nothing has been recorded in either window, so a falling friction count cannot be read as progress"
    : "the outcome signal is empty in one of the two windows, so a falling friction count cannot be read as progress";

  return (
    <p className="outcome-band">
      <span className="outcome-band-figures">
        Friction {current.friction_records} this {windowDays}-day window against{" "}
        {previous.friction_records} before it · wrong results {current.wrong_results} against{" "}
        {previous.wrong_results} · abandoned {current.abandoned} against {previous.abandoned}
      </span>{" "}
      <strong className="outcome-verdict">{word}</strong>
      {reading === "not_enough_data" ? (
        <>
          {" — "}
          <span className="outcome-band-why">{why}</span>
        </>
      ) : null}
    </p>
  );
}

/**
 * One record: the five columns, and beneath them a full-width sub-row carrying
 * AC2's three answers read back in place.
 *
 * The sub-row is always rendered and sits behind no disclosure. Hiding what was
 * wrong behind a click would leave the table a list of ticket ids, which is the
 * one thing an operator can already get from the Board.
 */
function ResultRow({ result }: { result: WrongResultRow }) {
  const uncovered = result.criterion === "";
  return (
    <Fragment>
      <tr>
        <th scope="row" className="outcome-ticket">
          <Link className="plan-link plan-mono" to={ticketPath(result.ticket_external_id)}>
            {result.ticket_external_id}
          </Link>
        </th>
        <td className="outcome-criterion" data-uncovered={uncovered ? "true" : undefined}>
          {uncovered ? <em className="outcome-uncovered">{UNCOVERED}</em> : result.criterion}
        </td>
        <td className="outcome-completed">
          <span className="plan-mono">{result.completed_by}</span>
        </td>
        <td className="outcome-discovered">
          <span className="plan-mono">{result.discovered_by}</span>
        </td>
        <td className="outcome-seen">{formatDay(result.first_seen_at.slice(0, 10))}</td>
      </tr>
      <tr className="outcome-detail-row">
        <td colSpan={COLUMNS.length}>
          <p className="outcome-what">{result.what_was_wrong}</p>
          <p className="plan-muted outcome-how">Discovered: {result.how_discovered}</p>
          <p className="plan-muted outcome-check">
            {result.could_a_check_have_caught_it
              ? "A check in the pipeline could have caught this"
              : "No check in the pipeline could have caught it"}
          </p>
        </td>
      </tr>
    </Fragment>
  );
}

function GroupTable({
  group,
  results,
  sort,
  onSort,
}: {
  group: WrongResultGroup;
  results: WrongResultRow[];
  sort: Sort;
  onSort: (key: SortKey) => void;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? results : results.slice(0, ROWS_PER_GROUP);
  const label = `${results.length} ${results.length === 1 ? "record" : "records"}`;

  return (
    <section className="outcome-group">
      <h3 className="outcome-group-head">
        <span className="plan-mono">{group.workspace_slug}</span>{" "}
        <span className="plan-muted">{label}</span>
      </h3>
      <table className="plan-table outcome-table" aria-label={`${group.workspace_slug} — ${label}`}>
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column.key} scope="col" aria-sort={sort.key === column.key ? sort.dir : "none"}>
                <Button
                  variant="plain"
                  className={`outcome-sort${sort.key === column.key ? ` sorted-${sort.dir}` : ""}`}
                  onClick={() => onSort(column.key)}
                >
                  {column.label}
                </Button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((result) => (
            <ResultRow key={result.result_key} result={result} />
          ))}
        </tbody>
      </table>
      {all || results.length <= ROWS_PER_GROUP ? null : (
        <Button variant="plain" className="plan-inline-btn" onClick={() => setAll(true)}>
          Show all {results.length} records in {group.workspace_slug}
        </Button>
      )}
    </section>
  );
}

export function InitiativeOutcome({ outcome }: { outcome: OutcomeRollUp }) {
  const [filter, setFilter] = useState("");
  const [uncoveredOnly, setUncoveredOnly] = useState(false);
  const [sort, setSort] = useState<Sort>(DEFAULT_SORT);

  const needle = filter.trim().toLowerCase();
  const groups = useMemo(
    () =>
      outcome.groups
        .map((group) => ({
          group,
          results: group.results.filter(
            (result) =>
              matchesFilter(result, needle) && (!uncoveredOnly || result.criterion === ""),
          ),
        }))
        // A group the filter emptied is not rendered as a heading with a nought
        // beside it: the operator asked to see what matches, not what does not.
        .filter((entry) => entry.results.length > 0)
        .map((entry) => ({
          ...entry,
          results: [...entry.results].sort((a, b) => compare(a, b, sort)),
        })),
    [outcome.groups, needle, sort, uncoveredOnly],
  );

  const band = (
    <ReadingBand
      current={outcome.current}
      previous={outcome.previous}
      windowDays={outcome.window_days}
      reading={outcome.reading}
    />
  );

  if (outcome.total_results === 0) {
    // The band stays above the empty copy: it is the line that says a falling
    // friction count cannot yet be read as progress, and it is needed most in
    // exactly the state where there is nothing else on screen. Neither control
    // is rendered, because there is nothing to filter.
    return (
      <div className="outcome-panel">
        {band}
        <div className="plan-empty">
          <p>{EMPTY}</p>
        </div>
      </div>
    );
  }

  const shown = groups.reduce((sum, entry) => sum + entry.results.length, 0);
  const onSort = (key: SortKey) =>
    setSort((current) =>
      current.key === key
        ? { key, dir: current.dir === "descending" ? "ascending" : "descending" }
        : { key, dir: key === "first_seen_at" ? "descending" : "ascending" },
    );

  return (
    <div className="outcome-panel">
      {band}
      <div className="outcome-filter">
        <label className="visually-hidden" htmlFor="outcome-filter">
          Filter records by ticket, criterion, or how the defect was discovered
        </label>
        <Input
          id="outcome-filter"
          value={filter}
          placeholder="Filter by ticket, criterion or discovery"
          onChange={(event) => setFilter(event.target.value)}
        />
        <label className="outcome-uncovered-toggle">
          <Input
            type="checkbox"
            checked={uncoveredOnly}
            onChange={(event) => setUncoveredOnly(event.target.checked)}
          />
          Uncovered by any criterion only
        </label>
        <span className="plan-muted outcome-filter-count">
          {shown} of {outcome.total_results} records · {outcome.uncovered_by_any_criterion} covered
          by no criterion
        </span>
      </div>
      <div className="plan-groups">
        {groups.map((entry) => (
          <GroupTable
            key={entry.group.workspace_slug}
            group={entry.group}
            results={entry.results}
            sort={sort}
            onSort={onSort}
          />
        ))}
      </div>
    </div>
  );
}
