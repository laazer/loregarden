import type { WorkItemType } from "../api/client";

/** Mirrors server VALID_HIERARCHY — parent types that may contain children. */
export const VALID_HIERARCHY: Record<WorkItemType, WorkItemType[]> = {
  initiative: ["milestone", "feature", "bug"],
  milestone: ["feature", "bug"],
  feature: ["capability", "bug"],
  capability: ["task", "bug"],
  task: [],
  bug: ["task"],
};

const TYPE_LABELS: Record<WorkItemType, string> = {
  initiative: "Initiative",
  milestone: "Milestone",
  feature: "Feature",
  capability: "Capability",
  task: "Task",
  bug: "Bug",
};

export function allowedChildTypes(parentType: WorkItemType): WorkItemType[] {
  return VALID_HIERARCHY[parentType] ?? [];
}

export function allowedParentTypes(childType: WorkItemType): WorkItemType[] {
  const parents: WorkItemType[] = [];
  for (const [parentType, children] of Object.entries(VALID_HIERARCHY) as [WorkItemType, WorkItemType[]][]) {
    if (children.includes(childType)) {
      parents.push(parentType);
    }
  }
  return parents;
}

export function canHaveChildren(parentType: WorkItemType): boolean {
  return allowedChildTypes(parentType).length > 0;
}

export function defaultChildType(parentType: WorkItemType): WorkItemType {
  const allowed = allowedChildTypes(parentType);
  if (allowed.length === 0) return "task";
  return allowed[0];
}

export function workItemTypeLabel(type: WorkItemType): string {
  return TYPE_LABELS[type];
}

export function addChildActionLabel(parentType: WorkItemType): string {
  const allowed = allowedChildTypes(parentType);
  if (allowed.length === 0) return "Add child";
  if (allowed.length === 1) return `Add ${TYPE_LABELS[allowed[0]].toLowerCase()}`;
  const names = allowed.map((t) => TYPE_LABELS[t].toLowerCase()).join(" or ");
  return `Add ${names}`;
}

/** Types with no parent: initiatives always, milestones unless an initiative owns one. */
export function isRootType(type: WorkItemType): boolean {
  return type === "initiative" || type === "milestone";
}

/**
 * Whether a new item of this type must say what done looks like. Mirrors the
 * server's `require_criteria`: a milestone or initiative is done when its
 * children are, so it may be created without.
 */
export function needsCriteria(type: WorkItemType): boolean {
  return type !== "milestone" && type !== "initiative";
}

/** Initiatives span workspaces and bind to none. */
export function isWorkspaceless(type: WorkItemType): boolean {
  return type === "initiative";
}
