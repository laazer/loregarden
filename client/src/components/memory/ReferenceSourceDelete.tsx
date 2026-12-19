/**
 * Removing a source from the reference library, with what goes and what stays.
 *
 * Drop is the other answer and is unchanged: it moves a row to Refused and
 * keeps its record. This is the one for a source that should not be in the
 * library at all — a repo added by mistake, a duplicate, a discovery run's bad
 * candidate. The tickets its passes wrote are *not* deleted, nor are the
 * learnings recorded on them, which is the sentence the warning always carries.
 *
 * Rendered by both library surfaces — the table's Actions column and the detail
 * panel's head — so the menu, the copy and the five states have one
 * implementation. The counts come from the `LibraryRow` already on screen, so
 * the modal opens filled: a loading state inside an irreversible confirm is the
 * one place an operator must not be asked to decide from numbers that have not
 * arrived.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { api } from "../../api/client";
import type { LibraryRow } from "../../api/referenceLibraryApi";
import { useDismissedInFlightFailure } from "../../hooks/useDismissedInFlightFailure";
import { memoryLibrarySourceFromPath, memoryPath } from "../../lib/appNavigation";
import { describeError, pushToast } from "../../state/toastStore";
import { OverflowMenu, OverflowMenuItem } from "../OverflowMenu";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { readSourceDeleteRefusal } from "./sourceDeleteRefusal";

/** `n thing`, or `n things`. */
function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** "a", "a and b", "a, b and c" — never a trailing "and" over one item. */
function sentenceList(parts: string[]): string {
  if (parts.length <= 1) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/**
 * The warning body, built from the **non-zero counts only**.
 *
 * Measured 2026-11-02: 113 of 154 sources have zero findings, 51 have zero
 * tickets, 5 have never been read. So the all-zero source is the common case,
 * and a four-row count table of zeros in front of an irreversible action is the
 * defect this rule exists to prevent — the modal never prints a "0".
 *
 * It is not a bullet list of the twelve child tables either: the operator is
 * deciding about a source, not about a schema, and the tables are the delete
 * service's business.
 */
function deleteWarning(source: LibraryRow): string[] {
  const destroyed = sentenceList(
    [
      source.passes > 0 ? count(source.passes, "pass", "passes") : "",
      source.findings > 0 ? count(source.findings, "finding", "findings") : "",
      source.unknowns > 0 ? count(source.unknowns, "unknown", "unknowns") : "",
      source.coverage_entries > 0
        ? count(source.coverage_entries, "coverage entry", "coverage entries")
        : "",
    ].filter(Boolean),
  );

  const lines = [
    destroyed
      ? `Deleting ${source.name} destroys ${destroyed}. This cannot be undone.`
      : `Nothing has been recorded against ${source.name} yet — it has never been read.`,
  ];

  // What stays gets its own sentence always, including when nothing is destroyed.
  lines.push(
    source.tickets > 0
      ? `Its ${count(source.tickets, "ticket", "tickets")} and the learnings recorded on them are kept.`
      : "No ticket is deleted.",
  );

  // `LibraryRow.tickets` counts resolved ids only, so a source can land
  // references that matched no ticket. Copy that silently destroys them is the
  // same class of defect as a silent failure.
  if (source.unresolved_refs > 0) {
    lines.push(
      source.unresolved_refs === 1
        ? "Its 1 unmatched ticket reference goes with it."
        : `Its ${source.unresolved_refs} unmatched ticket references go with it.`,
    );
  }
  return lines;
}

/**
 * The row's (or the panel's) overflow menu, holding Delete, and its confirm.
 *
 * Delete stays enabled in **every** view, Reading and Refused included: the
 * refusal is the server's to issue from a scan of the source's passes, the list
 * is up to 60s stale, and a second copy of that rule here would drift from the
 * one that decides. A `reading` row gets a note saying so and a confirm that
 * still works.
 */
export function ReferenceSourceDelete({ source }: { source: LibraryRow }) {
  const qc = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();
  const [requested, setRequested] = useState(false);
  const [open, setOpen] = useState(false);

  // Opened one commit after the menu item was picked, deliberately. The menu
  // returns focus to its trigger when its panel closes, and the dialog's focus
  // trap reads its opener during render — so a dialog mounted in the same
  // commit remembers the menu item it will never be able to focus again, and
  // closing it drops a keyboard operator on `<body>`. One commit later the
  // trigger holds focus, which is where the operator resumes.
  useEffect(() => {
    if (requested) setOpen(true);
  }, [requested]);

  // `ConfirmDialog` can be dismissed mid-flight, so the inline alert is not
  // always still on screen when the delete answers.
  const dismissed = useDismissedInFlightFailure(`Delete ${source.name}`);

  const remove = useMutation({
    // The dialog renders the failure inline, which for the 409 is the only
    // place the pass and its age are named; the global toast would park a
    // sticky "Action failed" beside it saying the same thing less well. When
    // the dialog is gone, `onError` toasts it rather than telling nobody.
    meta: { suppressErrorToast: true },
    mutationFn: () => api.deleteLibrarySource(source.id),
    onError: (error) => {
      dismissed.reportIfDismissed(error);
    },
    onSuccess: (result) => {
      setRequested(false);
      setOpen(false);
      pushToast({
        tone: "success",
        title: `Deleted ${source.name}`,
        message:
          result.passes > 0
            ? `${count(result.passes, "pass", "passes")} and what they recorded are gone; its tickets are kept.`
            : "Nothing had been recorded against it; its tickets are kept.",
      });
      void qc.invalidateQueries({ queryKey: ["reference-library"] });
      // The operator who pressed the button is never dropped on the panel's
      // "This source is no longer in the library." state — that one is for the
      // case where somebody else deleted it.
      if (memoryLibrarySourceFromPath(location.pathname) === source.id) {
        navigate({ pathname: memoryPath("library"), search: location.search });
      }
    },
  });

  function close() {
    setRequested(false);
    setOpen(false);
    // A dismissal mid-flight keeps the observer attached, or the delete's
    // failure would reach nobody at all: it is toasted instead.
    if (remove.isPending) dismissed.noteDismissal();
    else remove.reset();
  }

  const refusal = readSourceDeleteRefusal(remove.error);
  const errorText = remove.error
    ? (refusal?.detail ?? describeError(remove.error, "the delete request failed"))
    : null;

  const description = (
    <>
      {/* The server's refusal replaces this note in the dialog's own alert slot:
          two live regions saying different things about the same pass is worse
          than either. */}
      {!errorText && source.state === "reading" ? (
        <p className="rl-warn" role="status">
          A pass of {source.name} is being read now; deleting is refused while a pass is running.
        </p>
      ) : null}
      {/* ux-ok: not a fetched list and never empty — `deleteWarning` always
          returns the destroyed-or-nothing-recorded sentence plus the kept one,
          which is the whole point of criterion 9's zero case. */}
      {deleteWarning(source).map((line) => (
        <p key={line}>{line}</p>
      ))}
    </>
  );

  return (
    <>
      <OverflowMenu label={`${source.name} actions`} align="right">
        <OverflowMenuItem
          danger
          onSelect={() => {
            // A failure already toasted is not shown inline a second time on
            // the next open. Never while the request is still in flight: the
            // reset would detach the observer and lose the answer altogether.
            if (!remove.isPending) remove.reset();
            setRequested(true);
          }}
        >
          Delete {source.name}…
        </OverflowMenuItem>
      </OverflowMenu>
      <ConfirmDialog
        open={open}
        eyebrow="Reference library"
        title={`Delete ${source.name}?`}
        description={description}
        confirmLabel={`Delete ${source.name}`}
        pendingLabel={`Deleting ${source.name}…`}
        errorText={errorText}
        danger
        isSaving={remove.isPending}
        onClose={close}
        onConfirm={() => remove.mutate()}
      />
    </>
  );
}
