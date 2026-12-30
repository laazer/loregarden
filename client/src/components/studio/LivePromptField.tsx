/** The field a person edits an agent's or a skill's text in, or that text beside its file. */

import { Button } from "../ui/Button";
import { Textarea } from "../ui/Textarea";
import { PromptCompare } from "./PromptCompare";
import { roleFileTag, type PromptRecord } from "./promptRecord";

interface Props {
  id: string;
  label: string;
  hint?: string;
  placeholder?: string;
  /** The text as edited so far. */
  text: string;
  onText: (text: string) => void;
  readOnly?: boolean;
  /** The saved record, or null for one not saved yet. */
  record: PromptRecord | null;
  /** The editor holds edits not saved yet. */
  dirty: boolean;
  /** Show the live text beside its file in place of the field. */
  comparing: boolean;
  onCompare: (compare: boolean) => void;
}

export function LivePromptField({
  id,
  label,
  hint,
  placeholder,
  text,
  onText,
  readOnly,
  record,
  dirty,
  comparing,
  onCompare,
}: Props) {
  const differs = record !== null && roleFileTag(record) !== null;
  const showFile = differs && comparing;
  return (
    <div className="studio-field">
      <div className="role-field-head">
        <label htmlFor={showFile ? undefined : id} className="studio-field-label">
          {label}
        </label>
        {differs ? (
          <div className="role-field-views" role="group" aria-label={`${label} view`}>
            <Button variant="secondary" compact aria-pressed={!showFile} onClick={() => onCompare(false)}>
              Edit
            </Button>
            <Button variant="secondary" compact aria-pressed={showFile} onClick={() => onCompare(true)}>
              Compare with file
            </Button>
          </div>
        ) : null}
      </div>
      {showFile ? (
        <div className="role-field-compare">
          <PromptCompare key={record.slug} record={record} dirty={dirty} onReplaced={() => onCompare(false)} />
        </div>
      ) : (
        <>
          {hint ? (
            <p id={`${id}-hint`} className="studio-record-section-hint">
              {hint}
            </p>
          ) : null}
          <Textarea
            id={id}
            aria-describedby={hint ? `${id}-hint` : undefined}
            className="studio-textarea agent-role-textarea"
            value={text}
            readOnly={readOnly}
            onChange={(event) => onText(event.target.value)}
            placeholder={placeholder}
          />
        </>
      )}
    </div>
  );
}
