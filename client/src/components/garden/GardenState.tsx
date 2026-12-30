/**
 * What a surface shows in place of its rows. Separate components rather than one
 * with a `kind`, so the type decides what each may offer:
 *
 *  - `NothingYet`: none were ever made. Must say how to make one, or `null`
 *    where a person cannot (a pull request an agent opens) or the list's own
 *    header already holds that control.
 *  - `NoMatches`: some exist and a filter hides them. Its only control undoes
 *    the filter; there is no prop to offer "create" on it.
 *  - `AllClear`: zero is the good answer. At most a way on to other work.
 *  - `Gone`: the one thing this page is about does not exist. Offers the way back.
 *  - `LoadFailed`: we do not know. Names what failed, retries, and keeps the raw
 *    message behind a button.
 *
 * "Empty" is a claim about the world, so it is only sayable after a read
 * succeeded: branch on the failure first, then on loading, then on length.
 * `usePolledReadFailure` gives the failure that belongs in the rows' place.
 */

import { useState, type ReactNode } from "react";

import { failureReason } from "../../lib/failureReason";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { joinClasses } from "../ui/classNames";
import { WhyDialog } from "../ui/WhyDialog";
import { GardenMark, GardenScene, type GardenPlant } from "./GardenArt";
import "./GardenState.css";

interface StateSize {
  /** One line with a small mark, for a panel, a picker or a modal. */
  line?: boolean;
}

function GardenState({
  plant,
  title,
  note,
  actions,
  role,
  line = false,
}: StateSize & { plant: GardenPlant; title: ReactNode; note?: string; actions?: ReactNode; role?: "alert" }) {
  return (
    <div className={joinClasses("garden-state", line && "garden-state--line")} data-state={plant} role={role}>
      {line ? <GardenMark plant={plant} /> : <GardenScene plant={plant} />}
      <p className="garden-state-title">{title}</p>
      {note && !line ? <p className="garden-state-note">{note}</p> : null}
      {actions ? <div className="garden-state-actions">{actions}</div> : null}
    </div>
  );
}

export function NothingYet({
  title,
  action,
  line,
}: StateSize & {
  title: ReactNode;
  /** The control that makes the first one; `null` where a person cannot, or that control is already beside this. */
  action: ReactNode;
}) {
  return <GardenState plant="bare" title={title} actions={action} line={line} />;
}

export function NoMatches({
  title,
  clearLabel = "Clear the filter",
  onClear,
  line,
}: StateSize & {
  /** Names the filter that hid everything: "No ticket matches “capacity”". */
  title: ReactNode;
  clearLabel?: string;
  onClear: () => void;
}) {
  return (
    <GardenState
      plant="hidden"
      title={title}
      line={line}
      actions={
        <Button variant="secondary" compact={line} onClick={onClear}>
          {clearLabel}
        </Button>
      }
    />
  );
}

export function AllClear({
  title,
  onward,
  line,
}: StateSize & {
  title: ReactNode;
  /** Where else to go from here; never a control that makes rows. */
  onward?: ReactNode;
}) {
  return <GardenState plant="grown" title={title} actions={onward} line={line} />;
}

export function Gone({ title, wayBack, line }: StateSize & { title: ReactNode; wayBack: ReactNode }) {
  return <GardenState plant="bare" role="alert" title={title} actions={wayBack} line={line} />;
}

export function LoadFailed({
  what,
  error,
  onRetry,
  wayBack,
  line = false,
}: StateSize & {
  /** The thing that is missing, as it starts a sentence: "Work items". */
  what: string;
  error: unknown;
  /** The query's own `refetch`. */
  onRetry: () => Promise<unknown>;
  /** A second way out, where retrying may never work: "Back to Home". */
  wayBack?: ReactNode;
}) {
  // Only the person's own press: a poll in flight must not blink the button.
  const [retrying, setRetrying] = useState(false);
  const title = `${what} didn’t load`;
  const retry = () => {
    if (retrying) return;
    setRetrying(true);
    void onRetry().finally(() => setRetrying(false));
  };
  return (
    <GardenState
      plant="wilted"
      role="alert"
      title={title}
      note={failureReason(error)}
      line={line}
      actions={
        <>
          {/* aria-disabled, not disabled: a disabled button drops the focus that pressed it. */}
          <Button variant={line ? "secondary" : "primary"} compact={line} aria-disabled={retrying} onClick={retry}>
            {retrying ? "Trying…" : "Try again"}
          </Button>
          <WhyDialog text="See the error" label={`See the error: ${title}`} title={title} subtitle={failureReason(error)} compact={line}>
            <p className="why-recorded">{describeError(error, "The request failed without saying why.")}</p>
          </WhyDialog>
          {wayBack}
        </>
      }
    />
  );
}
