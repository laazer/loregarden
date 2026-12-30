import { useId, useState, type ReactNode } from "react";

import { IconCloseButton } from "../IconCloseButton";
import { Button } from "./Button";
import { ModalShell } from "./ModalShell";
import "./WhyDialog.css";

/**
 * "Why", and the whole of the answer when it is asked for.
 *
 * What a program wrote about a failure is reading matter: a stderr, a gate's
 * message, a queue's account of itself. Printed on the page it buries the state
 * and the action beside it, so the page says what happened in a few words and
 * this holds the rest. `ts_ux_states_check.cjs` refuses it anywhere else.
 */
export function WhyDialog({
  label,
  title,
  subtitle,
  text,
  trigger,
  compact = true,
  className,
  children,
}: {
  /** The button's accessible name, which must contain the visible text. Name the thing it is about. */
  label: string;
  title: string;
  subtitle?: string;
  /** What the button shows. Defaults to "Why". */
  text?: string;
  /** Visible button text. Defaults to "Why"; a fallback-gap names the adapter. Alias of `text`. */
  trigger?: string;
  compact?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const titleId = useId();
  const close = () => setOpen(false);
  const shown = text ?? trigger ?? "Why";
  return (
    <>
      <Button
        variant="secondary"
        compact={compact}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={label}
        className={className}
        title={shown}
        onClick={() => setOpen(true)}
      >
        {shown}
      </Button>
      <ModalShell open={open} onDismiss={close} labelledBy={titleId} panelClassName="modal-panel-wide">
        <div className="modal-header">
          <div>
            <h2 id={titleId} className="modal-title">
              {title}
            </h2>
            {subtitle ? <p className="modal-subtitle">{subtitle}</p> : null}
          </div>
          <IconCloseButton onClick={close} />
        </div>
        <div className="modal-body why-body scroll-focus-ring" role="group" aria-label="Full reason" tabIndex={0}>
          {children}
        </div>
      </ModalShell>
    </>
  );
}
