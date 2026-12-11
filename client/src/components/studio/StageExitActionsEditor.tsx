/**
 * A stage's exit actions: the switch that turns them on, one row per action,
 * and the add button. Shared by Workflow Studio's stage card and Gate Studio's
 * stage editor, so a requirement edited in either reads and saves the same way.
 */
import type {
  StudioExitAction,
  StudioExitActionRequirement,
  StudioExitActionRequirementCatalog,
} from "../../api/client";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { Select } from "../ui/Select";
import { exitActionKeyFromLabel } from "./studioWorkflowHelpers";

export function StageExitActionsEditor({
  idPrefix,
  enabled,
  actions,
  readOnly,
  catalog,
  onChange,
}: {
  /** Makes field ids unique when several stages render at once. */
  idPrefix: string;
  enabled: boolean;
  actions: StudioExitAction[];
  readOnly: boolean;
  catalog: StudioExitActionRequirementCatalog | undefined;
  onChange: (enabled: boolean, actions: StudioExitAction[]) => void;
}) {
  return (
    <>
      <label style={{ display: "flex", alignItems: "center", gap: 9, marginTop: 10, fontSize: "var(--fs-small)", color: "var(--txm)", cursor: "pointer", width: "fit-content" }}>
        <Input
          type="checkbox"
          checked={enabled}
          disabled={readOnly}
          onChange={(e) => onChange(e.target.checked, actions)}
          style={{ accentColor: "var(--ac)" }}
        />
        Resolve exit actions before leaving this stage
      </label>
      {enabled && (
        <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ fontSize: "var(--fs-micro)", color: "var(--txl)" }}>
            Available and permitted actions run with the responsible agent; only unmet
            requirements pause for an operator. Evaluated at run time.
          </div>
          {actions.map((action, actionIndex) => (
            <ExitActionEditorRow
              key={actionIndex}
              idPrefix={idPrefix}
              action={action}
              index={actionIndex}
              readOnly={readOnly}
              catalog={catalog}
              onChange={(next) => onChange(enabled, actions.map((existing, i) => (i === actionIndex ? next : existing)))}
              onRemove={() => onChange(enabled, actions.filter((_, i) => i !== actionIndex))}
            />
          ))}
          {!readOnly && (
            <Button
              variant="secondary"
              style={{ width: "fit-content", fontSize: "var(--fs-small)" }}
              onClick={() =>
                onChange(enabled, [
                  ...actions,
                  {
                    key: `exit-action-${actions.length + 1}`,
                    label: "",
                    requirement: { kind: "operator_judgment", decision_prompt: "" },
                  },
                ])
              }
            >
              Add exit action
            </Button>
          )}
        </div>
      )}
    </>
  );
}

function requirementLabel(kind: StudioExitActionRequirement["kind"]): string {
  return kind
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function defaultRequirementFromCatalog(
  kind: StudioExitActionRequirement["kind"],
  catalog: StudioExitActionRequirementCatalog | undefined,
): StudioExitActionRequirement {
  if (kind === "runtime_capability") {
    return { kind, capability_id: catalog?.capability_ids[0] ?? "" };
  }
  if (kind === "credential") {
    return { kind, credential_key: catalog?.credential_keys[0] ?? "" };
  }
  if (kind === "authority") {
    return { kind, authority_scope: catalog?.authority_scopes[0] ?? "" };
  }
  return { kind: "operator_judgment", decision_prompt: "" };
}

function ExitActionEditorRow({
  idPrefix,
  action,
  index,
  readOnly,
  catalog,
  onChange,
  onRemove,
}: {
  idPrefix: string;
  action: StudioExitAction;
  index: number;
  readOnly: boolean;
  catalog: StudioExitActionRequirementCatalog | undefined;
  onChange: (next: StudioExitAction) => void;
  onRemove: () => void;
}) {
  const kind = action.requirement.kind;
  const requirementKinds = catalog?.requirement_kinds ?? [kind];
  const setLabel = (label: string) => {
    onChange({
      ...action,
      label,
      key: exitActionKeyFromLabel(label, index),
    });
  };
  const setKind = (nextKind: StudioExitActionRequirement["kind"]) => {
    onChange({ ...action, requirement: defaultRequirementFromCatalog(nextKind, catalog) });
  };

  return (
    <div
      role="group"
      aria-label={`Exit action ${index + 1}`}
      style={{
        border: "1px solid var(--bd)",
        borderRadius: 8,
        padding: 10,
        display: "flex",
        flexDirection: "column",
        gap: 8,
        background: "var(--bg3)",
      }}
    >
      <div className="studio-stage-fields">
        <div>
          <label className="studio-stage-field-label" htmlFor={`${idPrefix}-exit-action-label-${index}`}>
            Action label
          </label>
          {readOnly ? (
            <div style={{ fontSize: "var(--fs-small)" }}>{action.label}</div>
          ) : (
            <Input
              id={`${idPrefix}-exit-action-label-${index}`}
              className="studio-stage-select"
              value={action.label}
              onChange={(e) => setLabel(e.target.value)}
            />
          )}
        </div>
        <div>
          <label className="studio-stage-field-label" htmlFor={`${idPrefix}-exit-action-kind-${index}`}>
            Requirement
          </label>
          {readOnly ? (
            <div style={{ fontSize: "var(--fs-small)", color: "var(--txm)" }}>
              {requirementLabel(kind)}
            </div>
          ) : (
            <Select
              id={`${idPrefix}-exit-action-kind-${index}`}
              className="studio-stage-select"
              value={kind}
              onChange={(e) => setKind(e.target.value as StudioExitActionRequirement["kind"])}
            >
              {requirementKinds.map((requirementKind) => (
                <option key={requirementKind} value={requirementKind}>
                  {requirementLabel(requirementKind)}
                </option>
              ))}
            </Select>
          )}
        </div>
      </div>

      {kind === "runtime_capability" && (
        <div>
          <label className="studio-stage-field-label" htmlFor={`${idPrefix}-exit-action-cap-${index}`}>
            Capability
          </label>
          {readOnly ? (
            <div style={{ fontSize: "var(--fs-small)" }}>{action.requirement.capability_id}</div>
          ) : (
            <Select
              id={`${idPrefix}-exit-action-cap-${index}`}
              className="studio-stage-select mono"
              value={action.requirement.capability_id}
              onChange={(e) =>
                onChange({
                  ...action,
                  requirement: { kind: "runtime_capability", capability_id: e.target.value },
                })
              }
            >
              {(catalog?.capability_ids ?? []).map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </Select>
          )}
        </div>
      )}
      {kind === "credential" && (
        <div>
          <label className="studio-stage-field-label" htmlFor={`${idPrefix}-exit-action-cred-${index}`}>
            Credential
          </label>
          {readOnly ? (
            <div style={{ fontSize: "var(--fs-small)" }}>{action.requirement.credential_key}</div>
          ) : (
            <Select
              id={`${idPrefix}-exit-action-cred-${index}`}
              className="studio-stage-select mono"
              value={action.requirement.credential_key}
              onChange={(e) =>
                onChange({
                  ...action,
                  requirement: { kind: "credential", credential_key: e.target.value },
                })
              }
            >
              {(catalog?.credential_keys ?? []).map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </Select>
          )}
        </div>
      )}
      {kind === "authority" && (
        <div>
          <label className="studio-stage-field-label" htmlFor={`${idPrefix}-exit-action-auth-${index}`}>
            Authority
          </label>
          {readOnly ? (
            <div style={{ fontSize: "var(--fs-small)" }}>{action.requirement.authority_scope}</div>
          ) : (
            <Select
              id={`${idPrefix}-exit-action-auth-${index}`}
              className="studio-stage-select mono"
              value={action.requirement.authority_scope}
              onChange={(e) =>
                onChange({
                  ...action,
                  requirement: { kind: "authority", authority_scope: e.target.value },
                })
              }
            >
              {(catalog?.authority_scopes ?? []).map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </Select>
          )}
        </div>
      )}
      {kind === "operator_judgment" && (
        <div>
          <label className="studio-stage-field-label" htmlFor={`${idPrefix}-exit-action-prompt-${index}`}>
            Decision prompt
          </label>
          {readOnly ? (
            <div style={{ fontSize: "var(--fs-small)" }}>{action.requirement.decision_prompt}</div>
          ) : (
            <Input
              id={`${idPrefix}-exit-action-prompt-${index}`}
              className="studio-stage-select"
              value={action.requirement.decision_prompt}
              onChange={(e) =>
                onChange({
                  ...action,
                  requirement: { kind: "operator_judgment", decision_prompt: e.target.value },
                })
              }
            />
          )}
        </div>
      )}

      {!readOnly && (
        <Button
          variant="secondary"
          style={{ width: "fit-content", fontSize: "var(--fs-micro)" }}
          aria-label={`Remove exit action ${index + 1}`}
          onClick={onRemove}
        >
          Remove
        </Button>
      )}
    </div>
  );
}
