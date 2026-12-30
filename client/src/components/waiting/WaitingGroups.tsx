import { useState } from "react";

import type { WaitingGroup, WaitingRow } from "../../api/waitingApi";
import { Input } from "../ui/Input";
import { Button } from "../ui/Button";
import { WaitRow } from "./WaitRow";
import { AllClear, NoMatches } from "../garden/GardenState";

/** Rows a group shows before "Show all": over a dozen near-identical rows is a wall. */
export const GROUP_PREVIEW = 10;
/** Past this many rows a group gets a filter beside it. */
const FILTER_FROM = 50;

const TITLES: Record<WaitingGroup, { title: string; empty: string }> = {
  you: { title: "Waiting on you", empty: "Nothing is waiting on you" },
  ticket: { title: "Waiting on another ticket", empty: "No ticket is held by another" },
  outside: { title: "Waiting outside", empty: "Nothing waits on anyone outside" },
};

function matches(row: WaitingRow, needle: string): boolean {
  const hay = `${row.ticket.external_id} ${row.ticket.title} ${row.text}`.toLowerCase();
  return hay.includes(needle.toLowerCase());
}

function Group({
  group,
  rows,
  workspaceSlug,
  onChanged,
}: {
  group: WaitingGroup;
  rows: WaitingRow[];
  workspaceSlug: string;
  onChanged: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [filter, setFilter] = useState("");
  const { title, empty } = TITLES[group];
  const filtered = filter ? rows.filter((row) => matches(row, filter)) : rows;
  const shown = expanded ? filtered : filtered.slice(0, GROUP_PREVIEW);
  const headingId = `waiting-group-${group}`;

  return (
    <section className="waiting-group" aria-labelledby={headingId}>
      <header className="waiting-section-head">
        <h2 id={headingId}>
          {title} <span className="waiting-count">{rows.length}</span>
        </h2>
        {expanded && rows.length > FILTER_FROM ? (
          <label className="waiting-filter">
            Filter
            <Input
              type="search"
              placeholder="Filter by ticket or reason"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </label>
        ) : null}
      </header>
      {rows.length === 0 ? (
        <AllClear line title={empty} />
      ) : filtered.length === 0 ? (
        <NoMatches line title={`No row matches “${filter}”`} onClear={() => setFilter("")} />
      ) : (
        <ul className="waiting-list">
          {shown.map((row) => (
            <WaitRow key={row.key} row={row} workspaceSlug={workspaceSlug} onChanged={onChanged} />
          ))}
        </ul>
      )}
      {filtered.length > GROUP_PREVIEW ? (
        <Button
          variant="secondary"
          compact
          aria-expanded={expanded}
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? "Show fewer" : `Show all ${filtered.length}`}
        </Button>
      ) : null}
    </section>
  );
}

/** The undated waits, each in the one group that says who can move it. */
export function WaitingGroups({
  groups,
  workspaceSlug,
  onChanged,
}: {
  groups: Record<WaitingGroup, WaitingRow[]>;
  workspaceSlug: string;
  onChanged: () => void;
}) {
  return (
    <div className="waiting-groups">
      {(["you", "ticket", "outside"] as const).map((group) => (
        <Group
          key={group}
          group={group}
          rows={groups[group]}
          workspaceSlug={workspaceSlug}
          onChanged={onChanged}
        />
      ))}
    </div>
  );
}
