/**
 * What the operator sets once for the whole batch, rather than 56 times.
 *
 * Split out of `ImportTicketsConfirmModal` (which is near its organization cap)
 * because these two rows hold selections nothing else on the surface reads: the
 * milestone to stamp on every item, and the one parent that items carrying no
 * parent of their own fall back to.
 *
 * The parent is a *default*, mirroring the server's
 * `TicketImportRequest.parent_external_id`: it is sent with the import rather
 * than written into the cards, so a card that already names a parent keeps it
 * and nothing the operator typed is overwritten. Without it a workspace holding
 * no container of the required type leaves every card reading
 * `No Capability available` with no way out but 56 selects — the state the
 * real-corpus run measured.
 */

import { useId, type ReactNode } from "react";

import type { TicketImportItem, TicketSummary } from "../api/client";
import {
  buildImportFeatureOptions,
  type ImportBatchParent,
  type ImportMilestoneOption,
  importParentTypes,
} from "../lib/importTicketPreview";
import {
  CapabilityQuickCreate,
  FeatureQuickCreate,
  optionSourceLabel,
} from "./ImportParentQuickCreates";
import { ImportQuickCreate } from "./ImportQuickCreate";
import { Button } from "./ui/Button";
import { Select } from "./ui/Select";

export interface ImportBatchDefaultsProps {
  disabled: boolean;
  /** The workspace's tickets are still loading, so every Select reads so. */
  optionsLoading: boolean;
  existingTickets: TicketSummary[];
  draftTickets: TicketImportItem[];
  milestoneOptions: ImportMilestoneOption[];
  parentOptions: ImportBatchParent[];
  /** Does any item in this batch require a parent at all? */
  parentRequired: boolean;
  /** How many items the parent default would answer for, as it currently reads. */
  parentlessCount: number;
  bulkMilestoneId: string;
  onBulkMilestoneChange: (externalId: string) => void;
  onApplyBulkMilestone: () => void;
  batchParentId: string;
  onBatchParentChange: (externalId: string) => void;
  onQuickCreateMilestone: (title: string) => void;
  onQuickCreateFeature: (title: string, milestoneKey: string) => void;
  onQuickCreateCapability: (title: string, featureKey: string) => void;
}

export function ImportBatchDefaults({
  disabled,
  optionsLoading,
  existingTickets,
  draftTickets,
  milestoneOptions,
  parentOptions,
  parentRequired,
  parentlessCount,
  bulkMilestoneId,
  onBulkMilestoneChange,
  onApplyBulkMilestone,
  batchParentId,
  onBatchParentChange,
  onQuickCreateMilestone,
  onQuickCreateFeature,
  onQuickCreateCapability,
}: ImportBatchDefaultsProps) {
  const milestoneFieldId = useId();
  const parentFieldId = useId();
  const featureOptions = buildImportFeatureOptions(existingTickets, draftTickets);
  const parentTypes = new Set(parentOptions.map((option) => option.work_item_type));
  // A workspace holding no capability at all offers no option to read the type
  // off, and that is exactly the batch that needs the control most — so which
  // quick-creates to offer is asked of `importParentTypes`, the same rule the
  // cards and the option builder ask, never a second table of it here.
  const requiredTypes = new Set(
    draftTickets.flatMap((ticket) => importParentTypes(ticket.work_item_type)),
  );
  const offerCapability = parentTypes.has("capability") || requiredTypes.has("capability");
  const offerFeature = offerCapability || parentTypes.has("feature") || requiredTypes.has("feature");

  return (
    <>
      <div className="modal-field">
        <label htmlFor={milestoneFieldId} className="modal-field-label">Assign milestone to all</label>
        <div className="import-bulk-milestone-row">
          <Select
            id={milestoneFieldId}
            className="btn-secondary filter-select"
            style={{ flex: 1, fontSize: "var(--fs-small)" }}
            value={bulkMilestoneId}
            disabled={disabled || optionsLoading}
            onChange={(event) => onBulkMilestoneChange(event.target.value)}
          >
            <option value="">{optionsLoading ? "Loading milestones…" : "Choose milestone…"}</option>
            {milestoneOptions.map((option) => (
              <option key={`bulk-${option.source}-${option.external_id}`} value={option.external_id}>
                {option.external_id} · {option.title}
                {optionSourceLabel(option.source)}
              </option>
            ))}
          </Select>
          <Button
            variant="secondary" className="btn-compact"
            disabled={disabled || !bulkMilestoneId}
            onClick={onApplyBulkMilestone}
          >
            Apply to all
          </Button>
          <ImportQuickCreate
            label="+ Milestone"
            placeholder="New milestone title"
            actionLabel="Add"
            disabled={disabled}
            onSubmit={onQuickCreateMilestone}
          />
        </div>
      </div>

      {parentRequired && (
        <ImportBatchParentField
          fieldId={parentFieldId}
          disabled={disabled}
          optionsLoading={optionsLoading}
          parentOptions={parentOptions}
          parentlessCount={parentlessCount}
          batchParentId={batchParentId}
          onBatchParentChange={onBatchParentChange}
          quickCreates={
            <>
              {offerCapability && (
                <CapabilityQuickCreate
                  disabled={disabled}
                  featureOptions={featureOptions}
                  onSubmit={onQuickCreateCapability}
                />
              )}
              {offerFeature && (
                <FeatureQuickCreate
                  disabled={disabled}
                  milestoneOptions={milestoneOptions}
                  onSubmit={onQuickCreateFeature}
                />
              )}
            </>
          }
        />
      )}
    </>
  );
}

/** What the default will do to this batch, as it currently reads. */
function batchParentHint(batchParentId: string, parentlessCount: number): string {
  if (parentlessCount === 0) return "Every item names its own parent, so this changes nothing.";
  const plural = parentlessCount === 1 ? "" : "s";
  if (batchParentId) {
    return (
      `Applies to the ${parentlessCount} item${plural} carrying no parent of their own. ` +
      "Items that name one keep it."
    );
  }
  return (
    `${parentlessCount} item${plural} carry no parent. ` +
    "Set one here instead of on every card."
  );
}

/** The parent-for-all row, with the sentence that says what it will answer for. */
function ImportBatchParentField({
  fieldId,
  disabled,
  optionsLoading,
  parentOptions,
  parentlessCount,
  batchParentId,
  onBatchParentChange,
  quickCreates,
}: {
  fieldId: string;
  disabled: boolean;
  optionsLoading: boolean;
  parentOptions: ImportBatchParent[];
  parentlessCount: number;
  batchParentId: string;
  onBatchParentChange: (externalId: string) => void;
  quickCreates: ReactNode;
}) {
  return (
    <div className="modal-field">
      <label htmlFor={fieldId} className="modal-field-label">Parent for items with none</label>
      <div className="import-bulk-milestone-row">
        <Select
          id={fieldId}
          className="btn-secondary filter-select"
          style={{ flex: 1, fontSize: "var(--fs-small)" }}
          value={batchParentId}
          disabled={disabled || optionsLoading}
          onChange={(event) => onBatchParentChange(event.target.value)}
        >
          <option value="">
            {optionsLoading
              ? "Loading work items…"
              : parentOptions.length === 0
                ? "Nothing here can be their parent yet — create one"
                : "No batch parent — set each card's own"}
          </option>
          {parentOptions.map((option) => (
            <option key={`batch-parent-${option.external_id}`} value={option.external_id}>
              {option.label}
            </option>
          ))}
        </Select>
        {quickCreates}
      </div>
      <p className="modal-hint" style={{ margin: "4px 0 0" }}>
        {batchParentHint(batchParentId, parentlessCount)}
      </p>
    </div>
  );
}
