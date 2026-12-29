import type { MergeQueueEntry } from "../../api/mergeQueueApi";
import { WhyDialog } from "../ui/WhyDialog";
import { entryHeadline, entryName } from "./mergeQueueLabels";

/** Why an entry stopped, in full: what to do, then the loop's own words, then the log. */
export function WhyStopped({ entry }: { entry: MergeQueueEntry }) {
  return (
    <WhyDialog
      label={`Why PR #${entry.pr_number} stopped`}
      title={entryHeadline(entry)}
      subtitle={`#${entry.pr_number} ${entryName(entry)}`}
    >
      {entry.next_step ? (
        <>
          <h3>What to do</h3>
          <p>{entry.next_step}</p>
        </>
      ) : null}
      {entry.artifact_ref ? (
        <p>Resolve it through {entry.artifact_ref}; the entry retries once that is done.</p>
      ) : null}
      {entry.conflicted_files.length > 0 ? (
        <>
          <h3>Conflicted files</h3>
          <ul className="mq-why-files">
            {entry.conflicted_files.map((file) => (
              <li key={file}>{file}</li>
            ))}
          </ul>
        </>
      ) : null}
      <h3>What the queue recorded</h3>
      <p className="why-recorded">{entry.detail || "No reason was recorded."}</p>
      {entry.log_tail ? (
        <>
          <h3>Failing log tail</h3>
          <pre className="mq-log scroll-focus-ring" role="group" aria-label="Failing log tail" tabIndex={0}>
            {entry.log_tail}
          </pre>
        </>
      ) : null}
    </WhyDialog>
  );
}
