import { useEffect, useId, useState } from "react";

import type { TicketImportItem, TicketSummary } from "../api/client";
import {
  applyMilestoneToTicket,
  applyParentToTicket,
  buildImportFeatureOptions,
  buildImportParentOptions,
  importParentTypes,
  importTicketHasParent,
  importTicketNeedsParent,
  parseAcceptanceCriteriaText,
  formatAcceptanceCriteriaText,
  priorityLabel,
  type ImportMilestoneOption,
} from "../lib/importTicketPreview";
import { importSourceDisplayPath } from "../lib/importPreviewStack";
import { workItemTypeLabel } from "../lib/workItemHierarchy";
import {
  CapabilityQuickCreate,
  FeatureQuickCreate,
  optionSourceLabel,
} from "./ImportParentQuickCreates";
import { ImportPreviewCardHeader } from "./ImportPreviewCardHeader";
import { ImportPreviewDependencyRows } from "./ImportPreviewDependencyRows";
import { ImportQuickCreate } from "./ImportQuickCreate";
import { Input } from "./ui/Input";
import { Select } from "./ui/Select";
import { Textarea } from "./ui/Textarea";

interface ImportTicketPreviewCardProps {
  ticket: TicketImportItem;
  index: number;
  total: number;
  milestoneOptions: ImportMilestoneOption[];
  existingTickets: TicketSummary[];
  batchTickets: TicketImportItem[];
  onChange: (ticket: TicketImportItem) => void;
  onQuickCreateMilestone: (title: string, ticketIndex: number) => void;
  onQuickCreateCapability: (title: string, featureKey: string, ticketIndex: number) => void;
  onQuickCreateFeature: (title: string, milestoneKey: string, ticketIndex: number) => void;
  disabled?: boolean;
  /** 1-based position in the rendered stack; defaults to `index + 1`. */
  position?: number;
  /** Past the collapse threshold the header becomes a disclosure control. */
  collapsible?: boolean;
  expanded?: boolean;
  onToggleExpanded?: () => void;
  /** The workspace's tickets are still loading, so no parent can be chosen yet. */
  optionsLoading?: boolean;
}

function PreviewField({
  label,
  value,
  mono = false,
  empty = "—",
  title,
}: {
  label: string;
  value: string;
  mono?: boolean;
  empty?: string;
  /** Hover detail, e.g. the absolute path behind a relative one. */
  title?: string;
}) {
  const display = value.trim() || empty;
  return (
    <div >
      <div className="import-preview-field-label">{label}</div>
      <div
        title={title}
        className={`import-preview-field-value${mono ? " import-preview-field-mono" : ""}${
          !value.trim() ? " import-preview-field-empty" : ""
        }`.trim()}
      >
        {display}
      </div>
    </div>
  );
}

function selectedMilestoneId(
  ticket: TicketImportItem,
  options: ImportMilestoneOption[],
): string {
  if (ticket.parent_ticket_id) {
    const match = options.find((option) => option.id === ticket.parent_ticket_id);
    if (match) return match.external_id;
  }
  if (ticket.parent_external_id) {
    return ticket.parent_external_id;
  }
  if (ticket.milestone) {
    const match = options.find(
      (option) => option.milestone === ticket.milestone || option.external_id === ticket.milestone,
    );
    if (match) return match.external_id;
  }
  return "";
}

function selectedParentKey(ticket: TicketImportItem): string {
  if (ticket.parent_ticket_id) return `id:${ticket.parent_ticket_id}`;
  if (ticket.parent_external_id) return `ext:${ticket.parent_external_id}`;
  return "";
}

export function ImportTicketPreviewCard({
  ticket,
  index,
  total,
  milestoneOptions,
  existingTickets,
  batchTickets,
  onChange,
  onQuickCreateMilestone,
  onQuickCreateCapability,
  onQuickCreateFeature,
  disabled = false,
  position,
  collapsible = false,
  expanded = true,
  onToggleExpanded,
  optionsLoading = false,
}: ImportTicketPreviewCardProps) {
  const fieldId = useId();
  const parentOptions = buildImportParentOptions(ticket, existingTickets, batchTickets);
  const featureOptions = buildImportFeatureOptions(existingTickets, batchTickets);
  const needsParent = importTicketNeedsParent(ticket.work_item_type);
  const missingParent = needsParent && !importTicketHasParent(ticket);
  const allowedParentTypes = importParentTypes(ticket.work_item_type);
  const canQuickCreateCapability = allowedParentTypes.includes("capability");
  const canQuickCreateFeature = allowedParentTypes.includes("feature");
  const milestoneValue = selectedMilestoneId(ticket, milestoneOptions);
  const parentValue = selectedParentKey(ticket);
  const missingTitle = !ticket.title.trim();
  const isOpen = !collapsible || expanded;
  const [acceptanceCriteriaText, setAcceptanceCriteriaText] = useState(() =>
    formatAcceptanceCriteriaText(ticket.acceptance_criteria),
  );

  useEffect(() => {
    setAcceptanceCriteriaText(formatAcceptanceCriteriaText(ticket.acceptance_criteria));
  }, [index, ticket.source_label]);

  const handleMilestoneChange = (externalId: string) => {
    if (!externalId) {
      onChange({ ...ticket, milestone: "", parent_ticket_id: null, parent_external_id: "" });
      return;
    }
    const milestone = milestoneOptions.find((option) => option.external_id === externalId);
    if (!milestone) return;
    onChange(applyMilestoneToTicket(ticket, milestone));
  };

  const handleParentChange = (key: string) => {
    if (!key) {
      onChange({ ...ticket, parent_ticket_id: null, parent_external_id: "" });
      return;
    }
    const parent = parentOptions.find(
      (option) => (option.id ? `id:${option.id}` : `ext:${option.external_id}`) === key,
    );
    if (!parent) return;
    onChange(applyParentToTicket(ticket, parent));
  };

  return (
    <article
      className={`import-preview-card${missingParent || missingTitle ? " import-preview-card-warning" : ""}`.trim()}
    >
      <ImportPreviewCardHeader
        ticket={ticket}
        position={position ?? index + 1}
        total={total}
        collapsible={collapsible}
        expanded={isOpen}
        disabled={disabled}
        onToggle={() => onToggleExpanded?.()}
      />

      {isOpen && (
      <div className="import-preview-grid">
        <div className="import-preview-field-span">
          <label htmlFor={`${fieldId}-title`} className="import-preview-field-label">Title</label>
          <Input
            id={`${fieldId}-title`}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)" }}
            value={ticket.title}
            disabled={disabled}
            placeholder="Work item title"
            onChange={(event) => onChange({ ...ticket, title: event.target.value })}
          />
          {missingTitle && (
            <p className="modal-hint" style={{ margin: "4px 0 0", color: "var(--amb)" }}>
              Required before import.
            </p>
          )}
        </div>

        <PreviewField label="Type" value={workItemTypeLabel(ticket.work_item_type)} />
        <PreviewField
          label="External ID"
          value={ticket.external_id || ""}
          mono
          empty="Auto-generated on import"
        />
        <PreviewField label="Priority" value={priorityLabel(ticket.priority)} />
        <PreviewField
          label="Source file"
          value={importSourceDisplayPath(ticket)}
          title={ticket.source_path || undefined}
          mono
        />
        <PreviewField label="Format" value={ticket.source_format || ""} mono />

        <div className="import-preview-field-span">
          <label htmlFor={`${fieldId}-milestone`} className="import-preview-field-label">Milestone</label>
          <div className="import-preview-control-row">
            <Select
              id={`${fieldId}-milestone`}
              className="btn-secondary filter-select"
              style={{ flex: 1, fontSize: "var(--fs-small)" }}
              value={milestoneValue}
              disabled={disabled || optionsLoading}
              onChange={(event) => handleMilestoneChange(event.target.value)}
            >
              <option value="">{optionsLoading ? "Loading milestones…" : "No milestone assigned"}</option>
              {milestoneOptions.map((option) => (
                <option key={`${option.source}-${option.external_id}`} value={option.external_id}>
                  {option.external_id} · {option.title}
                  {optionSourceLabel(option.source)}
                </option>
              ))}
            </Select>
            <ImportQuickCreate
              label="+ Milestone"
              placeholder="New milestone title"
              actionLabel="Add"
              disabled={disabled}
              onSubmit={(title) => onQuickCreateMilestone(title, index)}
            />
          </div>
          <p className="modal-hint" style={{ margin: "4px 0 0" }}>
            Groups the ticket under a milestone. Features and bugs also use this as their parent when
            no other parent is set.
          </p>
        </div>

        {needsParent && (
          <div className="import-preview-field-span">
            <label htmlFor={`${fieldId}-parent`} className="import-preview-field-label">Parent work item</label>
            <div className="import-preview-control-row">
              <Select
                id={`${fieldId}-parent`}
                className="btn-secondary filter-select"
                style={{ flex: 1, fontSize: "var(--fs-small)" }}
                value={parentValue}
                disabled={disabled || optionsLoading}
                onChange={(event) => handleParentChange(event.target.value)}
              >
                <option value="">
                  {parentOptions.length === 0 && allowedParentTypes.length > 0
                    ? `No ${allowedParentTypes.map((type) => workItemTypeLabel(type)).join(" or ")} available`
                    : "Select parent…"}
                </option>
                {parentOptions.map((option) => (
                  <option
                    key={`${option.source}-${option.id ?? option.external_id}`}
                    value={option.id ? `id:${option.id}` : `ext:${option.external_id}`}
                  >
                    {option.label}
                  </option>
                ))}
              </Select>
              {canQuickCreateCapability && (
                <CapabilityQuickCreate
                  disabled={disabled}
                  featureOptions={featureOptions}
                  onSubmit={(title, featureKey) =>
                    onQuickCreateCapability(title, featureKey, index)
                  }
                />
              )}
              {canQuickCreateFeature && (
                <FeatureQuickCreate
                  disabled={disabled}
                  milestoneOptions={milestoneOptions}
                  onSubmit={(title, milestoneKey) =>
                    onQuickCreateFeature(title, milestoneKey, index)
                  }
                />
              )}
            </div>
            {missingParent && (
              <p className="modal-hint" style={{ margin: "4px 0 0", color: "var(--amb)" }}>
                Required before import.
              </p>
            )}
          </div>
        )}

        <div className="import-preview-field-span">
          <div className="import-preview-field-label">Description</div>
          <div className="import-preview-field-value import-preview-field-block">
            {ticket.description?.trim() || "—"}
          </div>
        </div>

        {(
          <div className="import-preview-field-span">
            <label htmlFor={`${fieldId}-criteria`} className="import-preview-field-label">Acceptance criteria</label>
            <Textarea
              id={`${fieldId}-criteria`}
              className="btn-secondary filter-select import-preview-textarea"
              value={acceptanceCriteriaText}
              disabled={disabled}
              placeholder="- Criterion one&#10;- Criterion two"
              onChange={(event) => {
                const text = event.target.value;
                setAcceptanceCriteriaText(text);
                onChange({
                  ...ticket,
                  acceptance_criteria: parseAcceptanceCriteriaText(text),
                });
              }}
            />
            <p className="modal-hint" style={{ margin: "4px 0 0" }}>
              One criterion per line.
            </p>
          </div>
        )}

        <ImportPreviewDependencyRows dependencies={ticket.depends_on ?? []} />
      </div>
      )}
    </article>
  );
}
