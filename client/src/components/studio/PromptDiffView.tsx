/**
 * Two texts side by side, changed lines marked and identical runs folded. On a
 * narrow screen it is one column, each changed line led by − or +.
 */

import { useMemo, useState, type ReactNode } from "react";

import { promptDiff, type ChangedRow, type DiffWord, type FoldedRows } from "../../lib/promptDiff";
import { Button } from "../ui/Button";
import "./PromptDiffView.css";

function Words({ words }: { words: DiffWord[] }) {
  return words.map((word, index) => (word.changed ? <mark key={index}>{word.text}</mark> : word.text));
}

function Changed({ row }: { row: ChangedRow }) {
  return (
    <div className="prompt-diff-row">
      {row.before ? (
        <del className="prompt-diff-cell is-before">
          <Words words={row.before} />
        </del>
      ) : (
        <span className="prompt-diff-cell is-absent" />
      )}
      {row.after ? (
        <ins className="prompt-diff-cell is-after">
          <Words words={row.after} />
        </ins>
      ) : (
        <span className="prompt-diff-cell is-absent" />
      )}
    </div>
  );
}

function Same({ text }: { text: string }) {
  return (
    <div className="prompt-diff-row">
      <span className="prompt-diff-cell">{text}</span>
      {/* The same words again, for the eye only. */}
      <span className="prompt-diff-cell is-repeat" aria-hidden>
        {text}
      </span>
    </div>
  );
}

function Fold({ fold }: { fold: FoldedRows }) {
  const [open, setOpen] = useState(false);
  if (open) return fold.lines.map((text, index) => <Same key={index} text={text} />);
  return (
    <Button variant="plain" className="prompt-diff-fold" onClick={() => setOpen(true)}>
      {fold.lines.length} identical lines
    </Button>
  );
}

interface Props {
  before: string;
  after: string;
  beforeLabel: ReactNode;
  afterLabel: ReactNode;
  /** Names the comparison for a screen reader. */
  label: string;
  /** What can be done with the second text, beside its name. */
  afterAction?: ReactNode;
}

export function PromptDiffView({ before, after, beforeLabel, afterLabel, label, afterAction }: Props) {
  const diff = useMemo(() => promptDiff(before, after), [before, after]);
  return (
    <div className="prompt-diff" role="group" aria-label={label}>
      <div className="prompt-diff-head">
        <span className="prompt-diff-title">
          {beforeLabel}
          {diff.removed ? <span className="prompt-diff-count is-before">−{diff.removed}</span> : null}
        </span>
        <span className="prompt-diff-title">
          {afterLabel}
          {diff.added ? <span className="prompt-diff-count is-after">+{diff.added}</span> : null}
          {afterAction}
        </span>
      </div>
      {diff.rows.map((row, index) => {
        switch (row.kind) {
          case "changed":
            return <Changed key={index} row={row} />;
          case "same":
            return <Same key={index} text={row.text} />;
          case "fold":
            return <Fold key={index} fold={row} />;
        }
      })}
    </div>
  );
}
