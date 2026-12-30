/**
 * The Skills tab's first screen: is each skill current, and does all of it reach the
 * agent? Each name is the row's one action, a link to its page.
 *
 * Use is a second read. When only that fails the skills are still listed, and the
 * columns it fills say they are missing rather than zero.
 */

import { useState } from "react";
import { Link } from "react-router-dom";

import type { SkillUsage, StudioSkill } from "../../api/types";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { studioSkillComparePath, studioSkillPath } from "../../lib/appNavigation";
import { useIndexSort, type IndexColumn } from "../../lib/indexSort";
import {
  matchesSkillFilter,
  skillIndexRows,
  sortSkillRows,
  type SkillIndexRow,
  type SkillSortKey,
} from "../../lib/skillIndex";
import { formatRelativeAge } from "../../lib/timestamps";
import { NothingYet } from "../garden/GardenState";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { RoleFileLink } from "./RoleFileLink";
import { SkillReach } from "./SkillReach";
import {
  IndexLoadError,
  IndexStatsWarning,
  NoMatch,
  SortableHead,
  StudioIndexFrame,
  type IndexQuery,
} from "./StudioIndex";

const COLUMNS: IndexColumn<SkillSortKey>[] = [
  { key: "name", label: "Skill", numeric: false, first: "ascending" },
  { key: "reach", label: "Reaches the agent", numeric: false, first: "descending" },
  { key: "stages", label: "Used at", numeric: false, first: "descending" },
  { key: "runs", label: "Runs", numeric: true, first: "descending" },
  { key: "lastRun", label: "Last run", numeric: true, first: "descending" },
];
/** Stages named in a row before the rest are only counted. */
const STAGES_NAMED = 2;

function Stages({ stages }: { stages: string[] }) {
  if (!stages.length) return <span className="studio-index-muted">no stage</span>;
  const more = stages.length - STAGES_NAMED;
  return (
    <span className="skill-index-stages">
      {stages.slice(0, STAGES_NAMED).join(", ")}
      {more > 0 ? ` +${more}` : ""}
    </span>
  );
}

function SkillRow({ row, scale, usageReady }: { row: SkillIndexRow; scale: number; usageReady: boolean }) {
  const { skill } = row;
  return (
    <tr>
      <th scope="row">
        <Link className="studio-index-name" to={studioSkillPath(skill.slug)}>
          {skill.name}
        </Link>
        {skill.name === skill.slug ? null : <span className="studio-index-slug">{skill.slug}</span>}
        <RoleFileLink record={skill} to={studioSkillComparePath(skill.slug)} />
      </th>
      <td data-label="Reaches the agent">
        <SkillReach skill={skill} scale={scale} />
      </td>
      <td data-label="Used at">{usageReady ? <Stages stages={row.stages} /> : "—"}</td>
      <td className="num" data-label="Runs">
        {usageReady ? row.runs.toLocaleString() : "—"}
      </td>
      <td className="num" data-label="Last run">
        {row.lastRunAt ? (
          formatRelativeAge(row.lastRunAt)
        ) : (
          <span className="studio-index-muted">{usageReady ? "never" : "—"}</span>
        )}
      </td>
    </tr>
  );
}

interface Props {
  skills: IndexQuery<StudioSkill[]>;
  usage: IndexQuery<SkillUsage[]>;
}

export function SkillIndex({ skills, usage }: Props) {
  const [query, setQuery] = useState("");
  const failure = usePolledReadFailure(skills, "skills", Boolean(skills.data)).blocking;
  const { sort, onSort } = useIndexSort<SkillSortKey>({ key: "runs", dir: "descending" });

  if (failure) return <IndexLoadError what="Skills" error={failure.error} query={skills} />;
  if (!skills.data) return <PaneSkeleton variant="list" label="Loading skills…" />;

  const allRows = skillIndexRows(skills.data, usage.data ?? []);
  const rows = sortSkillRows(
    allRows.filter((row) => matchesSkillFilter(row, query)),
    sort.key,
    sort.dir,
  );
  const cut = allRows.filter((row) => row.cut > 0).length;
  const scale = Math.max(...allRows.map((row) => row.skill.prompt_length), 1);

  return (
    <StudioIndexFrame
      id="skill-index-title"
      title="Skills"
      summary={`${allRows.length} ${allRows.length === 1 ? "skill" : "skills"}${cut ? ` · ${cut} cut off` : ""}`}
      noun="skill"
      query={query}
      onQuery={setQuery}
    >
      <IndexStatsWarning query={usage}>Runs and stages did not load</IndexStatsWarning>
      {allRows.length === 0 ? (
        <NothingYet title="No skills yet" action={null} />
      ) : rows.length === 0 ? (
        <NoMatch noun="skill" query={query} onClear={() => setQuery("")} />
      ) : (
        <table className="studio-index-table">
          <SortableHead columns={COLUMNS} sort={sort} onSort={onSort} />
          <tbody>
            {rows.map((row) => (
              <SkillRow key={row.skill.slug} row={row} scale={scale} usageReady={Boolean(usage.data)} />
            ))}
          </tbody>
        </table>
      )}
    </StudioIndexFrame>
  );
}
