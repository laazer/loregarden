/**
 * The two "create the parent I am missing" controls a preview card offers.
 *
 * Split out of `ImportTicketPreviewCard` so the card stays about the fields of
 * one work item: each of these holds a selection of its own (which feature,
 * which milestone) and nothing else on the card reads it.
 */

import { useId, useState } from "react";

import type { buildImportFeatureOptions, ImportMilestoneOption } from "../lib/importTicketPreview";
import { ImportQuickCreate } from "./ImportQuickCreate";
import { Select } from "./ui/Select";

/** `(new)` for something this batch will create, `(import)` for another item in it. */
export function optionSourceLabel(source: ImportMilestoneOption["source"]): string {
  if (source === "quick") return " (new)";
  if (source === "import") return " (import)";
  return "";
}

export function CapabilityQuickCreate({
  disabled,
  featureOptions,
  onSubmit,
}: {
  disabled?: boolean;
  featureOptions: ReturnType<typeof buildImportFeatureOptions>;
  onSubmit: (title: string, featureKey: string) => void;
}) {
  const [featureKey, setFeatureKey] = useState("");
  const featureFieldId = useId();

  return (
    <ImportQuickCreate
      label="+ Capability"
      placeholder="New capability title"
      actionLabel="Add"
      disabled={disabled}
      extraRequired={!featureKey}
      onSubmit={(title) => onSubmit(title, featureKey)}
      extra={
        <div style={{ marginTop: 6 }}>
          <label htmlFor={featureFieldId} className="import-preview-field-label">Under feature</label>
          <Select
            id={featureFieldId}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)" }}
            value={featureKey}
            disabled={disabled}
            onChange={(event) => setFeatureKey(event.target.value)}
          >
            <option value="">
              {featureOptions.length === 0
                ? "No features available — create or import a feature first"
                : "Select feature…"}
            </option>
            {featureOptions.map((option) => (
              <option
                key={`cap-feature-${option.id ?? option.external_id}`}
                value={option.id ? `id:${option.id}` : `ext:${option.external_id}`}
              >
                {option.label}
              </option>
            ))}
          </Select>
        </div>
      }
    />
  );
}

export function FeatureQuickCreate({
  disabled,
  milestoneOptions,
  onSubmit,
}: {
  disabled?: boolean;
  milestoneOptions: ImportMilestoneOption[];
  onSubmit: (title: string, milestoneKey: string) => void;
}) {
  const [milestoneKey, setMilestoneKey] = useState("");
  const milestoneFieldId = useId();

  return (
    <ImportQuickCreate
      label="+ Feature"
      placeholder="New feature title"
      actionLabel="Add"
      disabled={disabled}
      extraRequired={!milestoneKey}
      onSubmit={(title) => onSubmit(title, milestoneKey)}
      extra={
        <div style={{ marginTop: 6 }}>
          <label htmlFor={milestoneFieldId} className="import-preview-field-label">Under milestone</label>
          <Select
            id={milestoneFieldId}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)" }}
            value={milestoneKey}
            disabled={disabled}
            onChange={(event) => setMilestoneKey(event.target.value)}
          >
            <option value="">
              {milestoneOptions.length === 0
                ? "No milestones available — create or import a milestone first"
                : "Select milestone…"}
            </option>
            {milestoneOptions.map((option) => (
              <option
                key={`feat-milestone-${option.source}-${option.external_id}`}
                value={option.external_id}
              >
                {option.external_id} · {option.title}
                {optionSourceLabel(option.source)}
              </option>
            ))}
          </Select>
        </div>
      }
    />
  );
}
