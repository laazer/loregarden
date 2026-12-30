/**
 * What a save of a changed prompt goes through: why it changed, kept with the version.
 * Nothing recorded a reason before, so the history of a prompt was a list of dates.
 */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";

import { api, type StudioAgent } from "../../api/client";
import { failureReason } from "../../lib/failureReason";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { ModalShell } from "../ui/ModalShell";
import { updatesEffect } from "./roleFile";

interface Props {
  open: boolean;
  agent: StudioAgent;
  /** The prompt about to be saved. */
  nextPrompt: string;
  /** Saves with the reason given; rejects when the save fails. */
  onSave: (reason: string) => Promise<unknown>;
  onSaved: () => void;
  onClose: () => void;
}

export function AgentPromptSaveDialog({ open, agent, nextPrompt, onSave, onSaved, onClose }: Props) {
  const id = useId();
  const field = useRef<HTMLInputElement>(null);
  const [reason, setReason] = useState("");
  const [refused, setRefused] = useState(false);
  // Whether updates stop depends on the file's text; a failed read is not worth a toast here.
  const file = useQuery({
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-role-file", agent.slug],
    queryFn: () => api.studioAgentRoleFile(agent.slug),
    enabled: open && agent.built_in,
  });
  const save = useMutation({
    meta: { suppressErrorToast: true },
    mutationFn: onSave,
    onSuccess: () => {
      setReason("");
      onSaved();
    },
  });
  const effect = agent.built_in && !file.isPending ? updatesEffect(agent, nextPrompt, file.data?.file_text) : null;
  const close = () => {
    save.reset();
    setRefused(false);
    onClose();
  };
  const problem = refused ? "Say what changed." : save.isError ? `Not saved. ${failureReason(save.error)}` : null;

  return (
    <ModalShell open={open} onDismiss={save.isPending ? undefined : close} labelledBy={`${id}-title`}>
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (save.isPending) return;
          if (!reason.trim()) {
            setRefused(true);
            field.current?.focus();
            return;
          }
          save.mutate(reason.trim());
        }}
      >
        <div className="modal-header">
          <h2 id={`${id}-title`} className="modal-title">
            Save {agent.name}
          </h2>
        </div>
        <div className="modal-body agent-save-body">
          <div>
            <label htmlFor={`${id}-reason`} className="studio-field-label">
              What changed?
            </label>
            <Input
              id={`${id}-reason`}
              ref={field}
              className="studio-input"
              value={reason}
              autoComplete="off"
              readOnly={save.isPending}
              aria-required
              aria-invalid={refused || undefined}
              aria-describedby={problem ? `${id}-problem` : undefined}
              onChange={(event) => {
                setReason(event.target.value);
                setRefused(false);
              }}
            />
          </div>
          {problem ? (
            <p id={`${id}-problem`} className="rl-warn" role="alert">
              {problem}
            </p>
          ) : null}
          {effect ? <p className="agent-save-effect">{effect}</p> : null}
        </div>
        <div className="modal-footer">
          <Button variant="secondary" disabled={save.isPending} onClick={close}>
            Cancel
          </Button>
          {/* aria-disabled, not disabled: a disabled button drops the focus that pressed it. */}
          <Button variant="primary" type="submit" aria-disabled={save.isPending || undefined}>
            {save.isPending ? "Saving…" : save.isError ? "Try again" : "Save"}
          </Button>
        </div>
      </form>
    </ModalShell>
  );
}
