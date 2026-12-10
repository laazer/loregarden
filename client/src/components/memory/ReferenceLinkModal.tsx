import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import { api } from "../../api/client";
import type { LibraryDetail, LinkTargetsResult } from "../../api/referenceLibraryApi";
import { linkTargetsSummary } from "../../lib/referenceLibrary";
import { describeError, pushToast } from "../../state/toastStore";
import { IconCloseButton } from "../IconCloseButton";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { Textarea } from "../ui/Textarea";
import { ReferenceTargetsPicker } from "./ReferenceTargetsPicker";

/** What a save did, for the toast and the section's status line. */
interface Saved {
  linked: LinkTargetsResult | null;
  unlinked: string[];
}

function minus(list: string[], drop: string[]): string[] {
  return list.filter((item) => !drop.includes(item));
}

/**
 * Change which workspaces a source serves, and link initiatives to it, in a
 * modal. The workspaces it serves start ticked: untick one to stop it serving
 * that workspace (what it already gave stays), tick another to add it. A
 * workspace added joins as enqueueing the URL from it would (a surveyed source
 * gets one pass for it); an initiative gains the source's open tickets, now and
 * as passes add more. Additions are written first, every name checked before
 * any is, so the source never passes through serving none.
 */
export function ReferenceLinkButton({
  detail,
  onLinked,
}: {
  detail: LibraryDetail;
  onLinked?: (result: LinkTargetsResult) => void;
}) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [workspaces, setWorkspaces] = useState<string[]>(detail.source.workspaces);
  const [initiatives, setInitiatives] = useState<string[]>([]);
  const [question, setQuestion] = useState("");
  const [why, setWhy] = useState("");
  const [failure, setFailure] = useState("");
  const ids = { title: useId(), question: useId(), why: useId() };
  const { source } = detail;
  const added = minus(workspaces, source.workspaces);
  const removed = minus(source.workspaces, workspaces);

  function openModal() {
    setWorkspaces(source.workspaces);
    setOpen(true);
  }

  function close() {
    setOpen(false);
    setWorkspaces(source.workspaces);
    setInitiatives([]);
    setQuestion("");
    setWhy("");
    setFailure("");
  }

  const link = useMutation({
    mutationFn: async (): Promise<Saved> => {
      const linked =
        added.length > 0 || initiatives.length > 0
          ? await api.linkSourceTargets(source.id, {
              workspace_slugs: added,
              initiative_ids: initiatives,
              question: question.trim(),
              queued_reason: why.trim(),
            })
          : null;
      const unlinked: string[] = [];
      for (const slug of removed) {
        try {
          await api.unserveSourceWorkspace(source.id, slug);
        } catch (error) {
          const done = [linked ? "the links were saved" : "", ...unlinked.map((s) => `${s} was unlinked`)].filter(Boolean);
          throw new Error(
            `${describeError(error, "the request failed")} (unlinking ${slug}${done.length ? `; ${done.join(", ")}` : ""})`,
          );
        }
        unlinked.push(slug);
      }
      return { linked, unlinked };
    },
    onSuccess: ({ linked, unlinked }) => {
      const parts = [
        linked ? linkTargetsSummary(source.name, linked) : "",
        unlinked.length ? `${source.name} no longer reads for ${unlinked.join(", ")}; what it gave them stays.` : "",
      ].filter(Boolean);
      pushToast({ tone: "success", title: `Updated ${source.name}`, message: parts.join(" ") });
      if (linked) onLinked?.(linked);
      close();
    },
    onError: (error) => {
      const message = describeError(error, "the request failed");
      setFailure(message);
      pushToast({ tone: "error", title: "Not every change was saved", message });
    },
    // A failure part-way still wrote what came before it: show the source as it is.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["reference-source", source.id] });
      void queryClient.invalidateQueries({ queryKey: ["reference-library"] });
      void queryClient.invalidateQueries({ queryKey: ["initiatives"] });
    },
  });

  if (source.state === "refused") return null;
  const linking = added.length + initiatives.length;
  const picked = linking + removed.length;
  const submitLabel =
    [linking ? `Link ${linking}` : "", removed.length ? `Unlink ${removed.length}` : ""].filter(Boolean).join(", ") ||
    "Save";
  return (
    <>
      <Button variant="secondary" compact aria-expanded={open} aria-haspopup="dialog" onClick={openModal}>
        Link workspaces and initiatives…
      </Button>
      <ModalShell open={open} onDismiss={link.isPending ? undefined : close} labelledBy={ids.title} panelClassName="modal-panel-wide">
        <form
          aria-label={`Link to ${source.name}`}
          onSubmit={(event) => {
            event.preventDefault();
            if (picked > 0 && workspaces.length > 0 && !link.isPending) link.mutate();
          }}
        >
          <div className="modal-header">
            <div>
              <h2 id={ids.title} className="modal-title">
                Link to {source.name}
              </h2>
              <p className="modal-subtitle">
                Tick a workspace to add it and untick one to stop reading for it; what it already gave a
                workspace stays. Its next review reads for what is ticked.
              </p>
            </div>
            <IconCloseButton disabled={link.isPending} onClick={close} />
          </div>
          <div className="modal-body rl-modal-body">
            <ReferenceTargetsPicker
              servedWorkspaces={source.workspaces}
              workspaces={workspaces}
              onWorkspaces={setWorkspaces}
              fixedInitiatives={detail.initiatives.map((i) => i.id)}
              initiatives={initiatives}
              onInitiatives={setInitiatives}
            />
            {added.length > 0 ? (
              <>
                <label htmlFor={ids.question}>What should it answer for them? (optional)</label>
                <Textarea
                  id={ids.question}
                  rows={2}
                  value={question}
                  onChange={(event) => setQuestion(event.target.value)}
                />
                <label htmlFor={ids.why}>Why there? (optional)</label>
                <Textarea id={ids.why} rows={2} value={why} onChange={(event) => setWhy(event.target.value)} />
              </>
            ) : null}
            {failure ? (
              <p className="rl-warn" role="alert">
                Not every change was saved: {failure}
              </p>
            ) : null}
          </div>
          <div className="modal-footer">
            <Button variant="secondary" disabled={link.isPending} onClick={close}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" disabled={picked === 0 || workspaces.length === 0 || link.isPending}>
              {link.isPending ? "Saving…" : submitLabel}
            </Button>
          </div>
        </form>
      </ModalShell>
    </>
  );
}
