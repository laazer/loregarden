import { IconCloseButton } from "./IconCloseButton";

import { useEffect, useId, useMemo, useRef, useState } from "react";

import type { TicketSummary, TicketTreeNode, WorkItemType } from "../api/client";
import { ParentTicketSelector } from "./ParentTicketSelector";
import {
  allowedChildTypes,
  defaultChildType,
  isRootType,
  isWorkspaceless,
  needsCriteria,
  workItemTypeLabel,
} from "../lib/workItemHierarchy";
import { Input } from "./ui/Input";
import { Select } from "./ui/Select";
import { Textarea } from "./ui/Textarea";
import { Button } from "./ui/Button";
import { ModalShell } from "./ui/ModalShell";
import { MAX_ACCEPTANCE_CRITERIA } from "../lib/criterionDrafts";
import { parseAcceptanceCriteriaText } from "../lib/importTicketPreview";

const WORK_ITEM_TYPES: { id: WorkItemType; label: string }[] = [
  { id: "initiative", label: "Initiative" },
  { id: "milestone", label: "Milestone" },
  { id: "feature", label: "Feature" },
  { id: "capability", label: "Capability" },
  { id: "task", label: "Task" },
  { id: "bug", label: "Bug" },
];

const REQUIRED_PARENT: Partial<Record<WorkItemType, WorkItemType>> = {
  feature: "milestone",
  capability: "feature",
  task: "capability",
  bug: "capability",
};

export interface CreateWorkItemDraft {
  title: string;
  work_item_type: WorkItemType;
  parent_ticket_id: string;
  description: string;
  acceptance_criteria: string;
  priority: number;
}

/** Text the form opens with. Its parent is then never guessed: see `initialDraft`. */
export interface CreateWorkItemPrefill {
  title: string;
  description: string;
}

interface CreateWorkItemModalProps {
  open: boolean;
  workspaceSlug: string;
  workspacePicker: boolean;
  workspaces: { slug: string; name: string }[];
  onWorkspaceSlugChange: (slug: string) => void;
  tickets: TicketSummary[];
  selectedTicketId: string | null;
  ticketTree: TicketTreeNode[];
  parentTicketId?: string | null;
  parentTicketTitle?: string;
  parentTicketType?: WorkItemType | null;
  lockParent?: boolean;
  prefill?: CreateWorkItemPrefill;
  isSaving: boolean;
  errorMessage?: string | null;
  onClose: () => void;
  onCreate: (draft: CreateWorkItemDraft) => void;
}

function findNode(nodes: TicketTreeNode[], id: string): TicketTreeNode | null {
  for (const node of nodes) {
    if (node.id === id) return node;
    const child = findNode(node.children, id);
    if (child) return child;
  }
  return null;
}

function initialDraft(
  tickets: TicketSummary[],
  selectedTicketId: string | null,
  ticketTree: TicketTreeNode[],
  lockedParent?: { id: string; type: WorkItemType } | null,
  prefill?: CreateWorkItemPrefill,
): CreateWorkItemDraft {
  const title = prefill?.title ?? "";
  const description = prefill?.description ?? "";
  if (lockedParent) {
    return {
      title,
      work_item_type: defaultChildType(lockedParent.type),
      parent_ticket_id: lockedParent.id,
      description,
      acceptance_criteria: "",
      priority: 3,
    };
  }

  const selected = selectedTicketId ? tickets.find((t) => t.id === selectedTicketId) : undefined;
  const selectedNode = selectedTicketId ? findNode(ticketTree, selectedTicketId) : null;

  let work_item_type: WorkItemType = "task";
  let parent_ticket_id = "";

  if (selected) {
    work_item_type = defaultChildType(selected.work_item_type);
    if (selected.work_item_type === "task" || selected.work_item_type === "bug") {
      parent_ticket_id = selected.parent_ticket_id ?? "";
    } else {
      parent_ticket_id = selected.id;
    }
  } else if (selectedNode) {
    work_item_type = defaultChildType(selectedNode.work_item_type);
    parent_ticket_id = selectedNode.id;
  } else if (!prefill) {
    work_item_type = "milestone";
  }

  return {
    title,
    work_item_type,
    parent_ticket_id,
    description,
    acceptance_criteria: "",
    priority: 3,
  };
}

/**
 * Has the operator put anything of their own in this draft yet? Everything they
 * type, plus the two fields they pick. `parent_ticket_id` is excluded because
 * the coherence effects below own it, not the operator.
 */
function isUntouched(draft: CreateWorkItemDraft, seeded: CreateWorkItemDraft): boolean {
  return (
    draft.title === seeded.title &&
    draft.description === seeded.description &&
    draft.acceptance_criteria === "" &&
    draft.work_item_type === seeded.work_item_type &&
    draft.priority === seeded.priority
  );
}

export function CreateWorkItemModal({
  open,
  workspaceSlug,
  workspacePicker,
  workspaces,
  onWorkspaceSlugChange,
  tickets,
  selectedTicketId,
  ticketTree,
  parentTicketId = null,
  parentTicketTitle = "",
  parentTicketType = null,
  lockParent = false,
  prefill,
  isSaving,
  errorMessage,
  onClose,
  onCreate,
}: CreateWorkItemModalProps) {
  const fieldId = useId();
  const lockedParent =
    lockParent && parentTicketId && parentTicketType
      ? { id: parentTicketId, type: parentTicketType }
      : null;

  const [draft, setDraft] = useState<CreateWorkItemDraft>(() =>
    initialDraft(tickets, selectedTicketId, ticketTree, lockedParent, prefill),
  );

  // Read inside the seeding effect without making every keystroke re-run it.
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const seededRef = useRef<CreateWorkItemDraft | null>(null);

  // `tickets` and `ticketTree` are here because a late-arriving list is what
  // decides the default type and parent — but they change identity on any
  // refetch, and on the re-render that follows a *refused* create. So only a
  // draft the operator has not touched is re-seeded; a typed draft survives,
  // which is what makes the 400's "your draft is still here" true.
  useEffect(() => {
    if (!open) {
      seededRef.current = null;
      return;
    }
    const seeded = seededRef.current;
    if (seeded && !isUntouched(draftRef.current, seeded)) return;
    const next = initialDraft(tickets, selectedTicketId, ticketTree, lockedParent, prefill);
    seededRef.current = next;
    setDraft(next);
  }, [open, selectedTicketId, tickets, ticketTree, lockedParent?.id, lockedParent?.type, prefill]);

  const criteriaCount = parseAcceptanceCriteriaText(draft.acceptance_criteria).length;

  const typeOptions = useMemo(() => {
    if (lockedParent) {
      return allowedChildTypes(lockedParent.type).map((id) => ({
        id,
        label: workItemTypeLabel(id),
      }));
    }
    return WORK_ITEM_TYPES;
  }, [lockedParent]);

  const parentOptions = useMemo(() => {
    const required = REQUIRED_PARENT[draft.work_item_type];
    if (!required) return [];
    return tickets.filter((t) => t.work_item_type === required);
  }, [draft.work_item_type, tickets]);

  useEffect(() => {
    if (lockParent) return;
    if (isRootType(draft.work_item_type)) {
      if (draft.parent_ticket_id) {
        setDraft((d) => ({ ...d, parent_ticket_id: "" }));
      }
      return;
    }
    // Any parent the type may hang off is kept, not only the usual one: a bug
    // may sit under a milestone and a task under a bug.
    const current = tickets.find((t) => t.id === draft.parent_ticket_id);
    if (current && allowedChildTypes(current.work_item_type).includes(draft.work_item_type)) return;
    // A prefilled draft came from somewhere other than the tree, so the first
    // ticket in the list is no guess at where it belongs; the operator picks.
    const fallback = prefill ? "" : (parentOptions[0]?.id ?? "");
    if (draft.parent_ticket_id !== fallback) {
      setDraft((d) => ({ ...d, parent_ticket_id: fallback }));
    }
  }, [draft.work_item_type, draft.parent_ticket_id, parentOptions, tickets, lockParent, prefill]);

  useEffect(() => {
    if (!lockedParent) return;
    const allowed = allowedChildTypes(lockedParent.type);
    if (!allowed.includes(draft.work_item_type)) {
      setDraft((d) => ({ ...d, work_item_type: defaultChildType(lockedParent.type) }));
    }
  }, [draft.work_item_type, lockedParent]);

  if (!open) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return <ModalShell open={false} onDismiss={undefined} labelledBy="create-work-item-title">{null}</ModalShell>;
  }

  const needsParent = !isRootType(draft.work_item_type);
  const workspaceless = isWorkspaceless(draft.work_item_type);
  const criteriaOwed = needsCriteria(draft.work_item_type) && criteriaCount === 0;
  const canSubmit =
    !criteriaOwed &&
    draft.title.trim().length > 0 &&
    (workspaceless || !!workspaceSlug) &&
    (!needsParent || !!draft.parent_ticket_id);

  const handleCreate = () => {
    if (!canSubmit) return;
    onCreate(draft);
  };

  const modalTitle = lockParent ? "Add sub-item" : "New work item";
  const modalSubtitle = lockParent
    ? `Under ${parentTicketTitle || parentTicketId}`
    : "Add an initiative, milestone, container, task, or bug to the tree";

  return (
    <ModalShell open onDismiss={isSaving ? undefined : onClose} labelledBy="create-work-item-title">
      <div className="modal-header">
        <div>
          <div className="state-label">{workspaceless ? "All workspaces" : workspaceSlug}</div>
          <h2 id="create-work-item-title" className="modal-title">
            {modalTitle}
          </h2>
          <p className="modal-subtitle">{modalSubtitle}</p>
        </div>
        <IconCloseButton disabled={isSaving} onClick={onClose} />
      </div>

      <div className="modal-body">
        {workspacePicker && !workspaceless && (
          <div className="modal-field">
            <label htmlFor={`${fieldId}-workspace`} className="modal-field-label">
              Workspace
            </label>
            <Select
              id={`${fieldId}-workspace`}
              className="btn-secondary filter-select"
              style={{ width: "100%", fontSize: "var(--fs-small)" }}
              value={workspaceSlug}
              disabled={isSaving || workspaces.length === 0}
              onChange={(e) => onWorkspaceSlugChange(e.target.value)}
            >
              {workspaces.length === 0 ? (
                <option value="">No workspaces available</option>
              ) : (
                workspaces.map((w) => (
                  <option key={w.slug} value={w.slug}>
                    {w.name}
                  </option>
                ))
              )}
            </Select>
          </div>
        )}

        {workspaceless ? (
          <p className="modal-hint">
            An initiative spans workspaces. Attach milestones from any workspace once it exists.
          </p>
        ) : (
          !workspaceSlug && (
            <p className="modal-hint">Select a workspace before creating work items.</p>
          )
        )}

        {errorMessage && (
          <p className="modal-hint" style={{ color: "var(--rdl)" }}>
            {errorMessage}
          </p>
        )}

        <div className="modal-field">
          <label htmlFor={`${fieldId}-type`} className="modal-field-label">Type</label>
          <Select
            id={`${fieldId}-type`}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)" }}
            value={draft.work_item_type}
            disabled={isSaving || typeOptions.length === 0}
            onChange={(e) =>
              setDraft((d) => ({ ...d, work_item_type: e.target.value as WorkItemType }))
            }
          >
            {typeOptions.map((t) => (
              <option key={t.id} value={t.id}>
                {t.label}
              </option>
            ))}
          </Select>
        </div>

        {needsParent && !lockParent && (
          <ParentTicketSelector
            workspaceSlug={workspaceSlug}
            value={draft.parent_ticket_id || null}
            onChange={(parentId) => setDraft((d) => ({ ...d, parent_ticket_id: parentId ?? "" }))}
            childWorkItemType={draft.work_item_type}
            allowNone={false}
            disabled={isSaving || !workspaceSlug}
            label="Parent"
            placeholder={`Choose a ${REQUIRED_PARENT[draft.work_item_type] ?? "parent"}…`}
            hint={
              parentOptions.length === 0
                ? `Create a ${workItemTypeLabel(REQUIRED_PARENT[draft.work_item_type]!)} first.`
                : undefined
            }
          />
        )}

        {needsParent && lockParent && (
          <div className="modal-field">
            <div className="modal-field-label">Parent</div>
            <div
              className="btn-secondary filter-select"
              style={{ width: "100%", fontSize: "var(--fs-small)", boxSizing: "border-box", opacity: 0.85 }}
            >
              {parentTicketTitle || parentTicketId}
            </div>
          </div>
        )}

        <div className="modal-field">
          <label htmlFor={`${fieldId}-title`} className="modal-field-label">Title</label>
          <Input
            id={`${fieldId}-title`}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)" }}
            value={draft.title}
            disabled={isSaving}
            placeholder="What needs to be done?"
            onChange={(e) => setDraft((d) => ({ ...d, title: e.target.value }))}
          />
        </div>

        <div className="modal-field">
          <label htmlFor={`${fieldId}-description`} className="modal-field-label">
            Description
          </label>
          <Textarea
            id={`${fieldId}-description`}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)", minHeight: 72, resize: "vertical" }}
            value={draft.description}
            disabled={isSaving}
            onChange={(e) => setDraft((d) => ({ ...d, description: e.target.value }))}
          />
        </div>

        {(
          <div className="modal-field">
            <label htmlFor={`${fieldId}-acceptance-criteria`} className="modal-field-label">
              Acceptance criteria (one per line)
            </label>
            {/* The count the server will see, so the operator reads it before the
                400 rather than after: blank lines and bullet markers are not
                criteria, and `parseAcceptanceCriteriaText` is what drops them. */}
            <span className="modal-hint" aria-live="polite">
              {`${criteriaCount} of ${MAX_ACCEPTANCE_CRITERIA}`}
              {criteriaOwed && " — add at least one: what will show this is done?"}
              {criteriaCount > MAX_ACCEPTANCE_CRITERIA && " — over the cap; file the extra work as a second ticket"}
            </span>
            <Textarea
              id={`${fieldId}-acceptance-criteria`}
              className="btn-secondary filter-select"
              style={{ width: "100%", fontSize: "var(--fs-small)", minHeight: 72, resize: "vertical" }}
              value={draft.acceptance_criteria}
              disabled={isSaving}
              placeholder="- Criterion one&#10;- Criterion two"
              onChange={(e) => setDraft((d) => ({ ...d, acceptance_criteria: e.target.value }))}
            />
          </div>
        )}

        <div className="modal-field">
          <label htmlFor={`${fieldId}-priority`} className="modal-field-label">Priority</label>
          <Select
            id={`${fieldId}-priority`}
            className="btn-secondary filter-select"
            style={{ width: "100%", fontSize: "var(--fs-small)" }}
            value={draft.priority}
            disabled={isSaving}
            onChange={(e) => setDraft((d) => ({ ...d, priority: Number(e.target.value) }))}
          >
            <option value={1}>P1 — High</option>
            <option value={2}>P2 — Medium</option>
            <option value={3}>P3 — Low</option>
          </Select>
        </div>
      </div>

      <div className="modal-footer">
        <Button variant="secondary" disabled={isSaving} onClick={onClose}>
          Cancel
        </Button>
        <Button variant="primary" disabled={isSaving || !canSubmit} onClick={handleCreate}>
          {isSaving ? "Creating…" : lockParent ? "Add sub-item" : "Create work item"}
        </Button>
      </div>
    </ModalShell>
  );
}
