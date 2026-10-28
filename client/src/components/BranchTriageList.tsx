import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import type { TicketState } from "../api/client";
import {
  checkoutBranchTriage,
  deleteBranchTriage,
  type BranchRemovalVerdict,
  type BranchTriageEntry,
  type BranchTriagePrStatus,
} from "../lib/branchTriageApi";
import { pushToast } from "../state/toastStore";
import { ticketPath } from "../lib/appNavigation";
import { useNavigate } from "react-router-dom";
import { BranchCheckoutConfirmModal } from "./BranchCheckoutConfirmModal";
import { BranchDeleteConfirmModal } from "./BranchDeleteConfirmModal";
import { BranchTriageCurrentTag } from "./BranchTriageCurrentTag";
import { BranchWorktreesModal } from "./BranchWorktreesModal";
import { STATE_COLORS, STATE_LABELS } from "./UpdateStateModal";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";
import "./BranchTriagePanel.css";

function branchNeedsWorktreeRemoval(branch: BranchTriageEntry): boolean {
  return branch.worktrees.length > 0;
}

function severityClass(severity: string) {
  if (severity === "high") return "high";
  if (severity === "medium") return "medium";
  return "low";
}

function ticketStateBadge(state: string) {
  const known = STATE_LABELS[state as TicketState];
  const color = STATE_COLORS[state as TicketState] ?? "var(--txm)";
  const label = known ?? state.replace(/_/g, " ");
  return (
    <span className="branch-triage-badge" style={{ color, borderColor: color }} title="Ticket state">
      {label}
    </span>
  );
}

function prBadgeLabelAndColor(pr: BranchTriagePrStatus): { label: string; color: string } {
  if (pr.state === "merged") return { label: "PR merged", color: "var(--grn)" };
  if (pr.state === "closed") return { label: "PR closed", color: "var(--rdl)" };
  if (pr.is_draft) return { label: "PR draft", color: "var(--txm)" };
  return { label: "PR open", color: "var(--blue)" };
}

function prStateBadge(pr: BranchTriagePrStatus) {
  const { label, color } = prBadgeLabelAndColor(pr);
  const title = pr.number ? `${pr.title} (#${pr.number})` : pr.title;
  return (
    <a
      className="branch-triage-badge"
      style={{ color, borderColor: color }}
      href={pr.url}
      target="_blank"
      rel="noreferrer"
      title={title}
      onClick={(event) => event.stopPropagation()}
    >
      {label}
    </a>
  );
}

export function BranchTriageList({
  workspaceSlug,
  branches,
  selectedBranch,
  onSelectBranch,
  onReviewBranch,
  onBranchDeleted,
}: {
  workspaceSlug: string;
  branches: BranchTriageEntry[];
  selectedBranch: string | null;
  onSelectBranch: (branch: string) => void;
  onReviewBranch: (branch: string) => void;
  onBranchDeleted?: (branch: string) => void;
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [deleteNotice, setDeleteNotice] = useState<string | null>(null);
  // What the receipt gate answered, when it refused or parked. Held apart from
  // the mutation's `error`: a refusal is not a failure and must not read as one.
  const [deleteVerdict, setDeleteVerdict] = useState<BranchRemovalVerdict | null>(null);
  const [branchPendingDelete, setBranchPendingDelete] = useState<BranchTriageEntry | null>(null);
  const [branchPendingCheckout, setBranchPendingCheckout] = useState<BranchTriageEntry | null>(null);
  const [worktreesBranchName, setWorktreesBranchName] = useState<string | null>(null);
  // A repo carries well over a hundred branches; the list needs a way to narrow it.
  const [filter, setFilter] = useState("");

  const checkout = useMutation({
    meta: { errorTitle: "Checkout branch" },
    mutationFn: (branch: string) => checkoutBranchTriage(workspaceSlug, branch),
    onSuccess: () => {
      setBranchPendingCheckout(null);
      qc.invalidateQueries({ queryKey: ["branch-triage", workspaceSlug] });
    },
  });

  const refreshBranches = (branch: string) => {
    onBranchDeleted?.(branch);
    qc.invalidateQueries({ queryKey: ["branch-triage", workspaceSlug] });
  };

  const remove = useMutation({
    meta: { errorTitle: "Delete branch" },
    mutationFn: ({
      branch,
      removeWorktrees,
      discardCommits,
    }: {
      branch: string;
      removeWorktrees: boolean;
      discardCommits: boolean;
    }) => deleteBranchTriage(workspaceSlug, branch, discardCommits, removeWorktrees),
    onSuccess: (result, { branch, removeWorktrees }) => {
      if (result.outcome === "refused" || result.outcome === "parked") {
        // Nothing was deleted, so the dialog stays up holding the gate's answer
        // and the control that leads out of it.
        setDeleteVerdict(result);
        setDeleteNotice(null);
        if (result.outcome === "parked") {
          pushToast({
            tone: "error",
            title: `${branch}: the checkout is parked, not deleted`,
            message: result.detail || `Parked at ${result.parked_path}`,
          });
        }
        qc.invalidateQueries({ queryKey: ["branch-triage", workspaceSlug] });
        return;
      }
      setDeleteVerdict(null);
      setBranchPendingDelete(null);
      refreshBranches(branch);
      if (result.already_gone) {
        setDeleteNotice(`${branch} was already removed — refreshing branch list.`);
        return;
      }
      if (removeWorktrees && result.removed_worktrees) {
        setDeleteNotice(`Removed worktree(s) and deleted ${branch}.`);
        return;
      }
      setDeleteNotice(`Deleted ${branch}.`);
    },
    onError: (error, { branch }) => {
      setDeleteVerdict(null);
      const message = error instanceof Error ? error.message : "Failed to delete branch";
      if (/not found/i.test(message)) {
        refreshBranches(branch);
        setDeleteNotice(`${branch} was already removed — refreshing branch list.`);
        return;
      }
      setDeleteNotice(null);
    },
  });

  const sorted = useMemo(
    () => [...branches].sort((a, b) => (b.issues.length - a.issues.length) || a.name.localeCompare(b.name)),
    [branches],
  );

  if (!sorted.length) {
    return <div className="branch-triage-empty">No branches found in this workspace repo.</div>;
  }

  // By branch name, or by a linked ticket's id: "which branch is lg-x-12 on?"
  const needle = filter.trim().toLowerCase();
  const shown = needle
    ? sorted.filter(
        (branch) =>
          branch.name.toLowerCase().includes(needle) ||
          branch.linked_tickets.some((ticket) => ticket.external_id.toLowerCase().includes(needle)),
      )
    : sorted;

  return (
    <div className="branch-triage-list">
      <Input
        type="search"
        className="branch-triage-filter"
        aria-label="Filter branches by name or linked ticket"
        placeholder={`Filter ${sorted.length} branches by name or ticket…`}
        value={filter}
        onChange={(event) => setFilter(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape" && filter) {
            event.preventDefault();
            setFilter("");
          }
        }}
      />
      {shown.length === 0 ? (
        <div className="branch-triage-empty">
          <p>No branch name or linked ticket contains “{filter.trim()}”.</p>
          <Button variant="secondary" compact onClick={() => setFilter("")}>
            Clear the filter
          </Button>
        </div>
      ) : null}
      <BranchCheckoutConfirmModal
        open={branchPendingCheckout !== null}
        branch={branchPendingCheckout}
        currentBranch={sorted.find((item) => item.is_current) ?? null}
        isCheckingOut={checkout.isPending}
        error={
          branchPendingCheckout && checkout.error instanceof Error ? checkout.error.message : null
        }
        onClose={() => {
          if (!checkout.isPending) setBranchPendingCheckout(null);
        }}
        onConfirm={() => {
          if (!branchPendingCheckout) return;
          checkout.mutate(branchPendingCheckout.name);
        }}
      />
      <BranchDeleteConfirmModal
        open={branchPendingDelete !== null}
        branch={branchPendingDelete}
        isDeleting={remove.isPending}
        error={
          branchPendingDelete && remove.error instanceof Error ? remove.error.message : null
        }
        outcome={deleteVerdict?.outcome}
        refusal={deleteVerdict}
        onClose={() => {
          if (!remove.isPending) {
            setDeleteVerdict(null);
            setBranchPendingDelete(null);
          }
        }}
        onConfirm={(discardCommits) => {
          if (!branchPendingDelete) return;
          setDeleteVerdict(null);
          remove.mutate({
            branch: branchPendingDelete.name,
            removeWorktrees: branchNeedsWorktreeRemoval(branchPendingDelete),
            discardCommits,
          });
        }}
      />
      <BranchWorktreesModal
        open={worktreesBranchName !== null}
        branch={sorted.find((item) => item.name === worktreesBranchName) ?? null}
        workspaceSlug={workspaceSlug}
        onClose={() => setWorktreesBranchName(null)}
      />
      {deleteNotice ? (
        <div className="branch-triage-delete-notice">{deleteNotice}</div>
      ) : !branchPendingDelete && remove.error ? (
        <div className="branch-triage-delete-error">
          {remove.error instanceof Error ? remove.error.message : "Failed to delete branch"}
        </div>
      ) : null}
      {shown.map((branch) => (
        <div
          key={branch.name}
          className={`branch-triage-card${selectedBranch === branch.name ? " selected" : ""}`}
          role="button"
          tabIndex={0}
          onClick={() => onSelectBranch(branch.name)}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") onSelectBranch(branch.name);
          }}
        >
          <div className="branch-triage-card-header">
            <span className="branch-triage-card-name">{branch.name}</span>
            {branch.is_current ? <BranchTriageCurrentTag /> : null}
          </div>

          <div className="branch-triage-card-meta">
            {branch.ahead > 0 ? <span>{branch.ahead} ahead</span> : null}
            {branch.behind > 0 ? <span>{branch.behind} behind</span> : null}
            {branch.dirty ? <span>dirty</span> : null}
            {branch.worktrees.length ? (
              <span title={branch.worktrees.map((item) => item.path).join("\n")}>
                {branch.worktrees.length} worktree{branch.worktrees.length === 1 ? "" : "s"}
              </span>
            ) : null}
            {branch.linked_tickets[0] ? (
              <span>{branch.linked_tickets[0].external_id || branch.linked_tickets[0].title}</span>
            ) : null}
            {branch.linked_tickets[0] && !(branch.is_base && branch.linked_tickets[0].state === "done")
              ? ticketStateBadge(branch.linked_tickets[0].state)
              : null}
            {branch.pr ? prStateBadge(branch.pr) : null}
          </div>

          {branch.issues.length ? (
            <div className="branch-triage-actions">
              {branch.issues.map((issue) => (
                <span
                  key={`${branch.name}-${issue.code}`}
                  className={`branch-triage-issue ${severityClass(issue.severity)}`}
                  title={issue.message}
                >
                  {issue.code.replace(/_/g, " ")}
                </span>
              ))}
            </div>
          ) : (
            <div className="branch-triage-card-meta">Looks healthy</div>
          )}

          <div className="branch-triage-actions">
            <button
              type="button"
              className="btn-secondary btn-compact"
              disabled={checkout.isPending}
              onClick={(event) => {
                event.stopPropagation();
                checkout.reset();
                setBranchPendingCheckout(branch);
              }}
            >
              Checkout
            </button>
            <button
              type="button"
              className="btn-secondary btn-compact"
              onClick={(event) => {
                event.stopPropagation();
                onReviewBranch(branch.name);
              }}
            >
              Diff review
            </button>
            <button
              type="button"
              className="btn-secondary btn-compact"
              onClick={(event) => {
                event.stopPropagation();
                setWorktreesBranchName(branch.name);
              }}
            >
              Worktrees{branch.worktrees.length ? ` (${branch.worktrees.length})` : ""}
            </button>
            {branch.linked_tickets[0] ? (
              <button
                type="button"
                className="btn-secondary btn-compact"
                onClick={(event) => {
                  event.stopPropagation();
                  navigate(ticketPath(branch.linked_tickets[0].id, "diff"));
                }}
              >
                Open ticket
              </button>
            ) : null}
            {!branch.is_current && !branch.is_base ? (
              <button
                type="button"
                className="btn-secondary btn-compact"
                disabled={remove.isPending}
                onClick={(event) => {
                  event.stopPropagation();
                  setDeleteNotice(null);
                  remove.reset();
                  setBranchPendingDelete(branch);
                }}
              >
                Delete
              </button>
            ) : null}
          </div>
        </div>
      ))}
    </div>
  );
}
