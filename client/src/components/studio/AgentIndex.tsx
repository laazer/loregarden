/**
 * Agent Studio's first screen. It answers one question: which agent's prompt
 * most needs reading, and is that judgement resting on enough runs to act on?
 *
 * The answer is the server's observed four-rung outcome posterior. The rate
 * cell prints the not-clean percent and its 95% credible interval as text, so
 * the evidence behind a figure is in the accessibility tree and not in a
 * tooltip, and the table ranks on the interval's lower bound. The interval's
 * width is what tells the operator a one-run agent is a one-run agent; there is
 * no client-side fade.
 *
 * Each agent name is the row's one action, a link to its editor.
 *
 * Run outcomes are a second read. If only that one fails the table still lists
 * the agents (so the editor is still one click away) and says the outcomes are
 * missing, rather than drawing every agent as never having run.
 */

import { useState } from "react";
import { Link } from "react-router-dom";

import type { AgentRunStats, StudioAgent } from "../../api/types";
import {
  agentIndexRows,
  isFailureAlert,
  matchesAgentFilter,
  ratePercent,
  sortAgentRows,
  type AgentIndexRow,
  type AgentSortKey,
} from "../../lib/agentIndex";
import { studioAgentComparePath, studioAgentPath } from "../../lib/appNavigation";
import { formatRelativeAge } from "../../lib/timestamps";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import {
  IndexLoadError,
  IndexStatsWarning,
  NoMatch,
  SortableHead,
  StudioIndexFrame,
  type IndexQuery,
} from "./StudioIndex";
import { useIndexSort, type IndexColumn } from "../../lib/indexSort";
import { NothingYet } from "../garden/GardenState";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { Button } from "../ui/Button";
import { roleFileTag } from "./roleFile";
import "./AgentIndex.css";

/**
 * Seven columns, six of them sortable. "Mostly" names the dominant non-clean
 * rung and is deliberately not sortable: ordering a categorical label answers
 * no question, and ordering it by its count would re-rank what the rate column
 * already ranks.
 */
const COLUMNS: IndexColumn<AgentSortKey>[] = [
  { key: "name", label: "Agent", numeric: false, first: "ascending" },
  { key: "runs", label: "Runs", numeric: true, first: "descending" },
  { key: "ruleBreaks", label: "Rule breaks", numeric: true, first: "descending" },
  { key: "rate", label: "Not-clean rate", numeric: true, first: "descending" },
  { key: "dominantRung", label: "Mostly", numeric: false, sortable: false },
  { key: "worst", label: "Fails most at", numeric: false, first: "descending" },
  { key: "lastRun", label: "Last run", numeric: true, first: "descending" },
];

interface Props {
  agents: IndexQuery<StudioAgent[]>;
  stats: IndexQuery<AgentRunStats[]>;
  ruleBreaks: IndexQuery<Record<string, number>>;
  onNewAgent: () => void;
  newAgentOpen: boolean;
}

/**
 * The percent and its interval, both as text. A measured zero ("every graded
 * run was clean") and nothing measured at all are different answers, so the
 * second one says so in words rather than printing 0%.
 */
function RateCell({ row }: { row: AgentIndexRow }) {
  if (row.runs === 0) return <span className="studio-index-muted">—</span>;
  if (row.rate === null || row.lowerBound === null || row.upperBound === null) {
    return <span className="studio-index-muted">not graded yet</span>;
  }
  const alert = isFailureAlert(row);
  return (
    <span className={`agent-index-rate${alert ? " is-alert" : ""}`}>
      <span className="agent-index-rate-track" aria-hidden>
        <span
          className="agent-index-rate-fill"
          style={{ transform: `scaleX(${Math.min(1, Math.max(0, row.rate))})` }}
        />
      </span>
      {ratePercent(row.rate)}%{" "}
      <span className="agent-index-rate-interval">
        ({ratePercent(row.lowerBound)}–{ratePercent(row.upperBound)}%)
      </span>
    </span>
  );
}

/** Shown only for a prompt that differs from its file; opens the two side by side. */
function RoleFileLink({ agent }: { agent: StudioAgent }) {
  const tag = roleFileTag(agent);
  if (!tag) return null;
  return (
    <Link
      className="studio-record-tag role-file-tag"
      data-state={agent.role_file_state}
      to={studioAgentComparePath(agent.slug)}
      aria-label={`${tag}: compare ${agent.name} with its file`}
    >
      {tag}
    </Link>
  );
}

export function AgentIndex({ agents, stats, ruleBreaks, onNewAgent, newAgentOpen }: Props) {
  const [query, setQuery] = useState("");
  const failure = usePolledReadFailure(agents, "agents", Boolean(agents.data)).blocking;
  const { sort, onSort } = useIndexSort<AgentSortKey>({ key: "rate", dir: "descending" });

  if (failure) return <IndexLoadError what="Agents" error={failure.error} query={agents} />;
  if (!agents.data) return <PaneSkeleton variant="list" label="Loading agents…" />;

  const statsReady = Boolean(stats.data);
  const breaksReady = Boolean(ruleBreaks.data) && !ruleBreaks.isError;
  const breaksPending = !breaksReady && !ruleBreaks.isError;
  const allRows = agentIndexRows(agents.data, stats.data ?? [], ruleBreaks.data ?? {});
  const rows = sortAgentRows(
    allRows.filter((row) => matchesAgentFilter(row, query)),
    sort.key,
    sort.dir,
  );
  const totalRuns = allRows.reduce((sum, row) => sum + row.runs, 0);
  const totalNotClean = allRows.reduce((sum, row) => sum + row.notClean, 0);
  const neverRun = statsReady ? allRows.filter((row) => !row.lastRunAt) : [];

  return (
    <StudioIndexFrame
      id="agent-index-title"
      title="Agents"
      summary={`${allRows.length} agents${
        statsReady
          ? ` · ${totalRuns.toLocaleString()} finished runs · ${totalNotClean.toLocaleString()} not clean`
          : ""
      }`}
      noun="agent"
      query={query}
      onQuery={setQuery}
      newLabel="New agent…"
      onNew={onNewAgent}
      newOpen={newAgentOpen}
    >
      <IndexStatsWarning query={stats}>
        Run outcomes did not load, so the table cannot rank agents yet
      </IndexStatsWarning>
      <IndexStatsWarning query={ruleBreaks}>Rule-break counts did not load</IndexStatsWarning>
      {breaksPending ? (
        <p className="studio-index-muted" role="status">
          Loading rule-break counts…
        </p>
      ) : null}

      {allRows.length === 0 ? (
        <NothingYet
          title="No agents yet"
          action={
            <Button variant="primary" onClick={onNewAgent}>
              New agent…
            </Button>
          }
        />
      ) : rows.length === 0 ? (
        <NoMatch noun="agent" query={query} onClear={() => setQuery("")} />
      ) : (
        <table className="studio-index-table">
          <SortableHead columns={COLUMNS} sort={sort} onSort={onSort} />
          <tbody>
            {rows.map((row) => (
              <tr key={row.agent.slug} className={isFailureAlert(row) ? "is-alert" : undefined}>
                <th scope="row">
                  <Link className="studio-index-name" to={studioAgentPath(row.agent.slug)}>
                    {row.agent.name}
                  </Link>
                  <span className="studio-index-slug">
                    {row.agent.slug}
                    {row.agent.built_in ? "" : " · custom"}
                  </span>
                  <RoleFileLink agent={row.agent} />
                </th>
                <td className="num" data-label="Runs">
                  {statsReady ? (
                    <>
                      {row.runs.toLocaleString()}
                      {row.ungraded > 0 ? (
                        <span className="studio-index-muted">
                          {" · "}
                          {row.ungraded.toLocaleString()} ungraded
                        </span>
                      ) : null}
                    </>
                  ) : (
                    "—"
                  )}
                </td>
                <td
                  className="num"
                  data-label="Rule breaks"
                  aria-busy={breaksPending || undefined}
                >
                  {breaksReady ? (
                    <Link className="studio-index-name" to={studioAgentPath(row.agent.slug, "rules")}>
                      {row.ruleBreaks.toLocaleString()}
                    </Link>
                  ) : breaksPending ? (
                    <span className="studio-index-muted">Loading…</span>
                  ) : (
                    "—"
                  )}
                </td>
                <td className="num" data-label="Not-clean rate">
                  {statsReady ? <RateCell row={row} /> : "—"}
                </td>
                <td className="agent-index-category" data-label="Mostly">
                  {row.dominantRung ? (
                    <>
                      <span className="agent-index-category-name">{row.dominantRung.rung}</span>{" "}
                      <span className="studio-index-muted">
                        {row.dominantRung.count.toLocaleString()}
                      </span>
                    </>
                  ) : (
                    <span className="studio-index-muted">—</span>
                  )}
                </td>
                <td className="agent-index-category" data-label="Fails most at">
                  {row.worstStage ? (
                    <>
                      <span className="agent-index-category-name">{row.worstStage.stage || "no stage"}</span>{" "}
                      <span className="studio-index-muted">{row.worstStage.failed.toLocaleString()}</span>
                    </>
                  ) : (
                    <span className="studio-index-muted">—</span>
                  )}
                </td>
                <td className="num" data-label="Last run">
                  {row.lastRunAt ? (
                    formatRelativeAge(row.lastRunAt)
                  ) : (
                    <span className="studio-index-muted">{statsReady ? "never" : "—"}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {statsReady && rows.length ? (
        <p className="studio-index-foot">
          Ranked by the credible lower bound of each agent’s not-clean rate; the bracketed interval
          is how much evidence that figure rests on.
          {neverRun.length
            ? ` ${neverRun.length} ${neverRun.length === 1 ? "agent has" : "agents have"} never run: ${neverRun
                .map((row) => row.agent.slug)
                .join(", ")}.`
            : ""}
        </p>
      ) : null}
    </StudioIndexFrame>
  );
}
