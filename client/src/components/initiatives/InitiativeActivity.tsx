import type { InitiativeView } from "../../api/client";
import { TicketLink } from "../TicketLink";
import { StatusChip } from "../ui/StatusChip";

/** Whether the initiative's own autopilot is on, said in a word either way. */
export function AutopilotStatus({ initiative }: { initiative: InitiativeView }) {
  return initiative.autopilot ? (
    <StatusChip tone="run" label="On" />
  ) : (
    <span className="initiative-muted">Off</span>
  );
}

/** The ticket an initiative's agents are on, the first of several plus how many more. */
export function ActiveTicket({ initiative }: { initiative: InitiativeView }) {
  const [first, ...rest] = initiative.active_tickets;
  if (!first) return <span className="initiative-muted">None</span>;
  return (
    <span className="initiative-table-active">
      <TicketLink ticketId={first.id} className="initiative-table-ticket" title={`Open ${first.external_id}: ${first.title}`}>
        <span className="initiative-mono">{first.external_id}</span> {first.title}
      </TicketLink>
      {rest.length > 0 ? (
        <span className="initiative-muted" title={rest.map((t) => t.external_id).join(", ")}>
          +{rest.length}
        </span>
      ) : null}
    </span>
  );
}

/** The same three answers as the overview's columns, for a card with no table above it. */
export function InitiativeActivityList({ initiative }: { initiative: InitiativeView }) {
  return (
    <dl className="initiative-activity" aria-label={`${initiative.title} activity`}>
      <div>
        <dt>Autopilot</dt>
        <dd>
          <AutopilotStatus initiative={initiative} />
        </dd>
      </div>
      <div>
        <dt>Agents</dt>
        <dd className={`initiative-table-count${initiative.agents_running ? "" : " initiative-muted"}`}>
          {initiative.agents_running}
        </dd>
      </div>
      <div>
        <dt>Active ticket</dt>
        <dd>
          <ActiveTicket initiative={initiative} />
        </dd>
      </div>
    </dl>
  );
}
