/**
 * Re-anchor ONE document, with a witness, from the reader.
 *
 * Design decisions D7-D10 (artifact e4e79202-e8be-427a-a1aa-2e427a3c8e06,
 * lg-code-knowledge-1189). Three things it must refuse to offer, each of them a
 * defect of the surveyed reference made impossible rather than merely
 * discouraged:
 *
 * 1. **Nothing that re-anchors more than this one document.** The mass form of a
 *    stamp with no witness is one command that launders a whole corpus back to
 *    fresh without a word of prose changing. There is no multi-select, no "all
 *    drifted", and no checkbox at all: the per-document FOREIGN attestation was
 *    one until a review found that this panel cannot carry it (see the
 *    attestation block below), so the panel names the command a person runs.
 * 2. **No submit at all for a vanished source.** A disabled button with no
 *    sentence is the same affordance an operator clicks at until it works, so
 *    there is no button: there is the sentence naming the file and the remedy,
 *    which is editing the document rather than pressing anything here.
 * 3. **No stamp without a witness.** The reason field is the operator's half of
 *    it, and it reaches the call; a field whose value never arrives is a witness
 *    in name only.
 *
 * Two traps the ui-design stage named, both load-bearing here. ModalShell's
 * documented way to say "not dismissible mid-save" is `onDismiss={undefined}`,
 * not a disabled prop. And an `aria-disabled` real button STILL FIRES its click,
 * so the submit is guarded inside the handler too — `ReaderHost.tsx` already
 * does exactly this for Copy.
 */

import { useId, useState } from "react";

import type { DocumentAnchorDrift, DocumentFreshness } from "../../api/types";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { ModalShell } from "../ui/ModalShell";
import "./DocumentReanchorModal.css";

/** D8: worst first. A flat list in server order buries the missing file. */
const DRIFT_ORDER: Record<DocumentAnchorDrift["drift"], number> = {
  missing: 0,
  changed: 1,
};

/** What the operator witnessed the re-anchor with. */
export interface DocumentReanchorInput {
  /** The recorded reason, e.g. `formatting-only`; "" when the body hash is the witness. */
  reason: string;
}

export interface DocumentReanchorModalProps {
  open: boolean;
  artifactId: string;
  title: string;
  freshness: DocumentFreshness;
  /** Omitted — not merely disabled — while a re-anchor is in flight. */
  onDismiss?: () => void;
  onReanchor: (input: DocumentReanchorInput) => Promise<void>;
}

export function DocumentReanchorModal({
  open,
  artifactId,
  title,
  freshness,
  onDismiss,
  onReanchor,
}: DocumentReanchorModalProps) {
  const headingId = useId();
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);

  const moved = [...freshness.drifts].sort((a, b) => DRIFT_ORDER[a.drift] - DRIFT_ORDER[b.drift]);
  const vanished = freshness.drifts.find((drift) => drift.drift === "missing");
  // Keyed on what the BODY cites, never on `anchor_count`: every one of the
  // 1,452 day-one documents has a count of 0 and an empty drift list, and
  // 1,452 of them have citations that resolve here this second. Reading the
  // count as "nothing to anchor to" withheld the only remedy the product ships
  // from exactly the corpus it was built for.
  const citesNothing = freshness.anchorable_citation_count === 0 && freshness.drifts.length === 0;
  // A vanished source is STICKY: the server refuses the write, so offering the
  // write here would be an affordance whose only outcome is a refusal.
  const canSubmit = !vanished && !citesNothing;

  async function submit() {
    // `aria-disabled` on a real <button> does not stop a click, and the second
    // one would write the anchor set twice.
    if (saving) return;
    setSaving(true);
    setFailure(null);
    try {
      await onReanchor({ reason });
    } catch (error) {
      // The draft survives and the retry is offered: the operator typed the
      // witness and must not have to type it again.
      setFailure(error);
    } finally {
      setSaving(false);
    }
  }

  return (
    <ModalShell
      open={open}
      // The documented spelling of "not dismissible mid-save". A disabled prop
      // would leave Escape and the backdrop still closing it over a write.
      onDismiss={saving ? undefined : onDismiss}
      labelledBy={headingId}
    >
      <h2 id={headingId} className="modal-title">
        {/* D7's decided copy, quotes included: document titles here routinely
            carry an em dash ("Prior art — reference survey"), and unquoted the
            heading reads as one run-on sentence. */}
        Re-anchor &ldquo;{title}&rdquo;
      </h2>

      {vanished ? (
        <p className="reader-fill reader-fill--error">
          This document anchors a file that no longer exists: {vanished.path}. A vanished source
          cannot be re-anchored — edit the document so it no longer derives from that file.
        </p>
      ) : citesNothing ? (
        <p className="reader-fill">
          This document cites no source file, so there is nothing to anchor it to. Add a citation
          of the file its prose depends on, then re-anchor it.
        </p>
      ) : null}

      {moved.length > 0 ? (
        <ul className="anchor-drift-list">
          {moved.map((drift) => (
            <li key={drift.path}>
              <code>{drift.path}</code> <span className="anchor-drift-word">{drift.drift}</span>
            </li>
          ))}
        </ul>
      ) : moved.length === 0 && !citesNothing ? (
        <p className="anchor-drift-empty">
          {freshness.anchor_count > 0
            ? `No anchored source has moved; ${freshness.anchor_count} anchor(s) were read.`
            : `This document has never been anchored. Re-anchoring it will anchor ` +
              `${freshness.anchorable_citation_count} cited source file(s) it names.`}
        </p>
      ) : null}

      {/* `canSubmit`, not `foreign_citations.length` alone: a document whose
          citations are ALL foreign has no local anchor to write, and the
          server refuses the write outright ("it is the write that cannot be
          empty", AC4) — so printing the attestation command there would send
          an operator to a command that fails. A vanished source is refused for
          its own reason. Both are `canSubmit === false`, and both already say
          what they are above. */}
      {canSubmit && freshness.foreign_citations.length > 0 ? (
        <div className="anchor-attest">
          {/* NOT a checkbox. AC6's attestation is a statement only a person can
              make — that this prose derives from no file in this repository,
              which no check can tell apart from a file this repository deleted
              — and this panel reaches the server over loopback HTTP, where
              nothing distinguishes an operator's browser from an orchestrated
              agent POSTing the same route (api/tickets.py's
              DocumentReanchorRequest withdraws the field for that reason). A
              checkbox here would be an attestation the product cannot stand
              behind, so the panel names the command a person runs instead. */}
          <p>
            {freshness.foreign_citations.length} of this document&rsquo;s citations resolve to no
            file tracked here. Re-anchoring below re-derives the{" "}
            {freshness.anchorable_citation_count} local anchor(s) and leaves those citations
            unattested, so the document stays <strong>Not anchored</strong>. Attesting that they
            name another repository is a person&rsquo;s call, made at a terminal:
          </p>
          <pre className="anchor-attest-command">
            <code>
              ./scripts/loregarden-cli.sh mcp call loregarden_reanchor_document{" "}
              artifact_id={artifactId} foreign_attested=true reason=&quot;
              {reason || "formatting-only"}&quot;
            </code>
          </pre>
          <ul className="anchor-foreign-list">
            {freshness.foreign_citations.map((path) => (
              <li key={path}>
                <code>{path}</code>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {canSubmit ? (
        <>
          <label className="anchor-reason">
            Why, if the body has not changed
            <Input
              type="text"
              value={reason}
              placeholder="formatting-only"
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          <div className="modal-footer">
            {onDismiss ? (
              <Button variant="secondary" onClick={onDismiss} disabled={saving}>
                Cancel
              </Button>
            ) : null}
            <Button
              variant="primary"
              aria-disabled={saving ? true : undefined}
              onClick={() => void submit()}
              data-artifact-id={artifactId}
            >
              {saving
                ? "Re-anchoring…"
                : failure
                  ? "Re-anchor again"
                  : "Re-anchor this document"}
            </Button>
          </div>
        </>
      ) : onDismiss ? (
        <div className="modal-footer">
          <Button variant="secondary" onClick={onDismiss}>
            Cancel
          </Button>
        </div>
      ) : null}

      {failure ? (
        // Under the submit row rather than as a toast behind the overlay: the
        // operator is looking straight at the thing that failed.
        <p className="reader-fill reader-fill--error" role="alert">
          Could not re-anchor this document. {describeError(failure, "The server refused the write.")}
        </p>
      ) : null}
    </ModalShell>
  );
}
